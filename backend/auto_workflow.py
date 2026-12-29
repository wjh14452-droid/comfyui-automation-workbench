"""Explicitly started, transactionally persisted text workflow."""
import copy
import hashlib
import json
import time
import uuid
from contextlib import contextmanager

from . import assets, visual_style, text_completion
from .content_review import job_notice
from .text_tasks import REASSEMBLY, STAGE_TASKS, TASKS
from .store import FlowError
from .input_budget import active_capacity, input_budget as capacity_budget, input_cost, known_input, request_cost
from .prop_ranking_input import ranking_key, selection_current

def _flow_job_ids(flow):
    return list(dict.fromkeys(([flow['job_id']] if flow.get('job_id') else []) + flow.get('job_ids', [])))

def _pending_single_receipt(flow, job):
    stage=flow.get('stage')
    return bool(stage in ('plan','asset_prompts') and job.get('status')=='UNKNOWN'
                and not job.get('published') and job.get('project_id')==flow['project_id']
                and job.get('kind') in REASSEMBLY and job['kind'] in STAGE_TASKS[stage]
                and flow.get('job_id')==job.get('id') and _flow_job_ids(flow)==[job['id']])


def provider_account_block(job):
    from .text_provider_state import account_failure
    return bool(account_failure(job))

_RETRY_REMAINDER = '已记录本次重发确认；其余未完成任务仍需确认，尚未重发。'
_BOARD_REMAINDER = '部分分镜结果待处理；其他已完成结果已保存。'


def _filtered_board_notice(episode_id):
    return f'{episode_id}：上游明确限制本集内容，已保留回执，未重发。'


def _filtered_board(job):
    """A terminal refusal concerns one storyboard, never account outages."""
    diagnostic=((job or {}).get('artifacts') or {}).get('diagnostic') or {}
    return bool(job and job.get('kind')=='storyboard' and job.get('episode_id')
        and job.get('status')=='FAILED' and diagnostic.get('category')=='content_restriction'
        and (diagnostic.get('finish_reason')=='content_filter'
             or (isinstance(diagnostic.get('refusal'),str) and diagnostic['refusal'].strip()))
        and diagnostic.get('http_status') in (None,200))


def _release_confirmed_empty_boards(flow,ids,acknowledged):
    # This helper only runs after per-ID consent and project/version checks.
    # A non-empty receipt or a repair chain must retain its recovery source.
    from .response_repair import provider_blocked
    empty=[j for j in acknowledged if j.get('kind')=='storyboard' and j.get('episode_id')
        and j.get('status')=='UNKNOWN' and not j.get('raw') and not j.get('repair_candidate_raw')
        and not j.get('auto_repair_of_job_id') and not j.get('published') and not provider_blocked(j)
        and not (j.get('request') or {}).get('patch_contract')
        and not ((j.get('artifacts') or {}).get('diagnostic') or {}).get('partial_content_chars')]
    if not empty:return ids
    released={j['id'] for j in empty}
    flow['retry_job_ids']=list(dict.fromkeys([*flow.get('retry_job_ids',[]),*(j['id'] for j in empty)]))
    flow['retry_count']=flow.get('retry_count',0)+1
    for job in empty:flow.setdefault('auto_storyboard_sources',{}).pop(job['episode_id'],None)
    return [jid for jid in ids if jid not in released]


def storyboard_schema_rejected(job):
    if not job or job.get('kind') != 'storyboard' or job.get('status') != 'FAILED':
        return False
    diagnostic = (job.get('artifacts') or {}).get('diagnostic') or {}
    body = (job.get('raw') or '')[:2000].casefold()
    return (job.get('send_state') == 'TERMINAL' and diagnostic.get('http_status') == 400
            and 'invalid schema' in body)


def storyboard_empty_truncation(job):
    if not job or job.get('kind') != 'storyboard' or job.get('status') != 'FAILED':
        return False
    diagnostic = (job.get('artifacts') or {}).get('diagnostic') or {}
    return (job.get('send_state') == 'TERMINAL' and diagnostic.get('category') == 'output_truncated'
            and not (job.get('raw') or '').strip())


def storyboard_empty_service_failure(job):
    if not job or job.get('kind') != 'storyboard' or job.get('status') != 'FAILED':
        return False
    from .transient_retry import temporary_service_error
    diagnostic=(job.get('artifacts') or {}).get('diagnostic') or {}
    return (job.get('send_state')=='TERMINAL' and bool(job.get('service_retry_exhausted'))
            and not (job.get('raw') or '').strip()
            and not diagnostic.get('partial_content_chars')
            and (diagnostic.get('category')=='upstream_unavailable' or temporary_service_error(diagnostic)))


def local_preparation_block(job):
    # Deterministic local assembly exceptions are not network failures.
    # Stop this flow's fan-out, preserving all sibling jobs and receipts.
    if not job or job.get('status')!='FAILED' or job.get('physical_dispatch_count'):
        return False
    diagnostic=(job.get('artifacts') or {}).get('diagnostic') or {}
    return (diagnostic.get('category')=='unexpected_error' and diagnostic.get('phase')=='prepare'
            and diagnostic.get('request_sent') is False and diagnostic.get('dispatch_started') is False)

def reset_unsent_storyboard_jobs(flow,ids,failed):
    """Explicit continuation recreates only unsent local failures, without
    retrying a paid request or dropping the retained parent of a repair."""
    unsent=[j for j in failed if local_preparation_block(j)]
    if not unsent:return ids
    unsent_ids={j['id'] for j in unsent}
    flow['retry_count']=flow.get('retry_count',0)+1
    flow['retry_job_ids']=list(dict.fromkeys(flow.get('retry_job_ids',[])+[j['id'] for j in unsent]))
    sources=flow.setdefault('auto_storyboard_sources',{})
    for job in unsent:
        eid=job.get('episode_id')
        parent=job.get('auto_repair_of_job_id')
        if parent:sources[eid]=parent
        else:sources.pop(eid,None)
    return [jid for jid in ids if jid not in unsent_ids]

def prop_catalog_fingerprint(catalog):
    from . import native
    candidates = []
    for asset in catalog:
        if asset.get('asset_type') != 'PROP': continue
        item = copy.deepcopy(asset)
        definition = item.get('definition')
        if isinstance(definition, str):
            try: definition = json.loads(definition)
            except ValueError: definition = None
        if isinstance(definition, dict):
            definition.pop('independent_image_required', None)
            item['definition'] = definition
        candidates.append(item)
    return native.digest(candidates)


class AutoWorkflow:
    def __init__(self, engine):
        self.engine = engine
        self.store = engine.store

    def _flows(self):
        return self.store.state['workbench'].setdefault('auto_flows', {})

    def _start_job(self, project_id, body):
        # The coordinator only needs the job and resulting version, not the
        # expensive full project page (including every storyboard).
        return self.engine.start_job(project_id,{**body,'_compact_result':True})

    def start_manual_planning(self, project_id, body):
        """Both planning buttons use the same catalog/props/relations coordinator."""
        rid = body.get('request_id')
        if not isinstance(rid, str) or not rid.strip() or len(rid) > 200:
            raise FlowError('REQUEST_ID_REQUIRED', '需要唯一request_id。')
        with self.store.project_write(project_id):
            project = self.store.project(project_id)
            from .project_text_route import require
            require(self.store.connection,project_id,'auto')
            flows = self._flows()
            flow = next((f for f in flows.values() if f['project_id'] == project_id
                         and f.get('manual_plan_request_id') == rid), None)
            previous = (flow or {}).get('initial_job_id') or self.store.state['requests'].get(project_id + ':' + rid)
            if previous:
                self.store.load_scoped_jobs(project_id=project_id, ids=[previous])
                job = self.store.state['jobs'][previous]
                if job['kind'] != 'plan' and not (flow and flow.get('initial_job_id') == previous):
                    raise FlowError('REQUEST_ID_CONFLICT', '请求编号已用于其他任务。', 409)
            else:
                self.store.expected(project, body)
                if not project['draft']['confirmed'] or project['draft'].get('source_stale'):
                    raise FlowError('DRAFT_UNCONFIRMED', '请先确认本次制作稿。', 422)
                mode = self.engine.provider.profile().get('mode')
                if body.get('expected_provider_mode', mode) != mode:
                    raise FlowError('EXECUTION_MODE_CHANGED', '执行模式已变化，请刷新后核对。', 409)
                self.store.load_text_jobs(project_id)
                if any(j['project_id'] == project_id and j['status'] in ('QUEUED','RUNNING')
                       and not j['kind'].startswith('media_') for j in self.store.state['jobs'].values()):
                    raise FlowError('JOB_IN_PROGRESS', '本项目已有执行中的文本任务。', 409)
                started = self.start(project_id, project['version'])
                flow = flows[started['id']]
                frozen = (project.get('planning_staging') or {}).get('frozen') or {}
                all_staged = bool(frozen) and set(frozen.get('source_versions', {})) == {e['id'] for e in project['episodes']}
                phase = 'catalog'
                if all_staged:
                    catalog = frozen['catalog']
                    needs_props = any(a['asset_type'] == 'PROP' for a in catalog) and not selection_current(project,catalog)
                    phase = 'props' if needs_props else 'relationships'
                flow.update(stage='plan', plan_phase=phase, manual_plan_request_id=rid)
                self.advance(flow['id'])
                if not flow.get('job_id') or flow.get('status') != 'ACTIVE':
                    raise FlowError('PLAN_START_FAILED', flow.get('error') or '未能提交规划阶段任务。', 422)
                job = self.store.state['jobs'][flow['job_id']]
                flow['initial_job_id'] = job['id']
                self.store.save()
            result = self.engine._public_job(job)
        return {'job':result, 'project':self.engine.detail(project_id)}

    def _scoped_flow_project(self, flow_id):
        with self.store.read_context():
            row=self.store.connection.execute("SELECT json_extract(value,?) AS pid FROM meta WHERE key='workbench'",('$.auto_flows.'+flow_id+'.project_id',)).fetchone()
            pid=row['pid'] if row else None
        if not pid:raise FlowError('NOT_FOUND','自动流程不存在。',404)
        return pid

    def _load_flow_jobs(self, flow_id, pid):
        from .project_text_route import require
        require(self.store.connection,pid,'auto')
        flow=self._flows().get(flow_id)
        if not flow or flow.get('project_id')!=pid:raise FlowError('NOT_FOUND','自动流程不存在。',404)
        # Engine.start_job fetches the selected repair source. Recovery follows
        # parent IDs on demand, without loading every earlier episode's snapshot.
        self.store.load_text_jobs(pid)
        jobs=self.store.state['jobs']
        from .text_atomic import stopped_board_ids, restore_stopped_boards
        extra=stopped_board_ids(flow,self.store.connection)
        self.store.load_scoped_jobs(project_id=pid,ids=[jid for jid in _flow_job_ids(flow)+extra
                                    if jid not in jobs or jobs[jid]['kind'].startswith('media_')])
        if extra:
            restore_stopped_boards(flow,self.store.project(pid),jobs)

    def _prompt_batch(self, project, ids):
        registry = self.store.state.get('workbench', {}).get('text_interfaces', {})
        profile = registry.get('items', {}).get(registry.get('active_id'), {})
        capacity = profile.get('capacity') or {}
        output_limit = capacity.get('output_tokens')
        input_budget = capacity_budget(capacity)
        output_batch = max(1, output_limit // 2048) if type(output_limit) is int and output_limit > 0 else len(ids) if known_input(capacity) else 8
        # Try the largest permitted group first; no repeated request construction
        # when the complete set fits the user's configured input budget.
        candidate = ids[:output_batch]
        def fits(batch):
            request = self.engine.request_for(project, 'asset_prompts', asset_ids=batch)
            return request_cost(request, capacity) <= input_budget
        if not candidate or fits(candidate):
            return candidate
        # Parent and rule compaction can change prefix sizes. Keep the first
        # overflow boundary, and never rebuild the already rejected full batch.
        size = next((n for n in range(1, len(candidate)) if not fits(candidate[:n])), len(candidate))
        if size > 1:return candidate[:size-1]
        if not known_input(capacity):return candidate[:1]
        raise FlowError('PROMPT_INPUT_CAPACITY', '单项资产和剧本上下文可能超过输入容量，请检查模型容量或缩小剧本上下文。', 422)

    def _continue_truncated_relationship(self, flow, project, job):
        from .planning_followup import terminal_relationship_truncation
        if (flow.get('stage') != 'plan' or flow.get('plan_phase') != 'relationships'
                or flow.get('job_id') != job.get('id') or flow.get('job_ids')
                or not terminal_relationship_truncation(job)
                or not self.engine._reassembly_matches(job)):
            return False

        if (job.get('raw') or '').strip():
            try:
                self.engine.reassemble_plan(project['id'], {
                    'expected_version': project['version'], 'source_job_id': job['id'],
                    '_compact_result': True,
                })
            except FlowError:
                pass  # An incomplete or invalid body is kept as the original receipt.
            else:
                flow.update(status='ACTIVE', error=None)
                return True

        episode_ids = job.get('batch_episode_ids') or []
        if len(episode_ids) <= 1:
            return False
        smaller = min(flow.get('relationship_batch_size') or len(episode_ids), len(episode_ids)//2)
        pending = list(dict.fromkeys([*(flow.get('relationship_repair_pending_ids') or []), *episode_ids]))
        flow.setdefault('automatic_batch_reductions', []).append({
            'source_job_id': job['id'], 'episode_ids': list(episode_ids), 'new_batch_size': smaller,
        })
        flow.update(status='ACTIVE', job_id=None, error=None, version=project['version'],
                    retry_count=flow.get('retry_count', 0)+1, relationship_batch_size=smaller,
                    relationship_repair_pending_ids=pending)
        return True

    def _recover_dialogue_scope_history(self,flow,p,current):
        """Read only this flow's bounded, exact retry chain; never apply failed patches."""
        import re
        from . import native
        from .response_json import decode_response
        from .source_review import sparse_scope_diagnostic,visible_repair_ids,stage_repair_continuation
        review=(p.get('draft_staging') or {}).get('independent_review') or {}
        candidate=(review.get('candidate') or {}).get('source_span_prefix')
        if candidate is None:return
        request_id=current.get('request_id') or ''
        match=re.fullmatch(r'(auto:'+re.escape(flow['id'])+r':dialogue_repair:[^:]+:r)(\d+)',request_id)
        if not match:return
        scope=current.get('request',{}).get('repair_allowed_ids') or []
        if not scope:return
        if current.get('base_version')==p['version']:
            stage_repair_continuation(review,p['source'],current)
        ids=[]
        for number in range(max(0,int(match.group(2))-2),int(match.group(2))+1):
            rid=match.group(1)+str(number)
            row=self.store.connection.execute('SELECT job_id FROM request_receipts WHERE project_id=? AND request_id=?',(p['id'],rid)).fetchone()
            if row:ids.append(row['job_id'])
        jobs=self.store.state['jobs']
        if current.get('id')==flow.get('job_id') and hasattr(self.store,'load_scoped_jobs'):
            self.store.load_scoped_jobs(project_id=p['id'],ids=[jid for jid in ids if jid not in jobs])
        for jid in ids:
            job=jobs.get(jid)
            if not job:continue
            snapshot=job.get('input_snapshot') or {};snapshot_review=(snapshot.get('draft_staging') or {}).get('independent_review') or {}
            if (job.get('project_id')!=p['id'] or job.get('kind')!='dialogue_repair' or job.get('status')!='FAILED'
                or job.get('stage')!='response_format' or current.get('base_version')!=p['version']
                or job.get('base_version')!=snapshot.get('version') or job.get('base_version')>current.get('base_version') or snapshot.get('source')!=p.get('source')
                or (snapshot_review.get('candidate') or {}).get('source_span_prefix')!=candidate
                or snapshot_review.get('issues')!=review.get('issues') or job.get('request',{}).get('repair_allowed_ids')!=scope):continue
            try:
                failed,_=decode_response(job.get('raw') or '')
                diagnostic=sparse_scope_diagnostic(failed,job['request'])
            except (ValueError,TypeError,KeyError):continue
            if not diagnostic:continue
            if job['id']==current['id']:
                review['repair_scope_feedback']={'allowed_ids':scope,'diagnostic':diagnostic,'candidate_sha':native.digest(candidate),'source_sha':native.digest(p['source'])}
            visible=visible_repair_ids(job['request'])
            clues=review.setdefault('context_verification_ids',[])
            for patch in failed.get('patches',[]):
                sid=patch.get('source_line_id') if isinstance(patch,dict) else None
                if isinstance(patch,dict) and patch.get('unchanged') is not True and isinstance(sid,str) and sid in visible-set(scope) and sid not in clues:clues.append(sid)

    def _graph_enabled(self, flow):
        return bool(flow.get('langgraph_enabled') and getattr(self.engine, 'langgraph_automatic', False))

    @staticmethod
    def _graph_prompt_stage(flow):
        return bool(flow.get('stage') == 'video_prompts' and flow.get('langgraph_handoff')
                    and flow.get('langgraph_enabled') and not flow.get('langgraph_complete'))

    def _project_paused_boards(self, result, project):
        """Filter a view copy before choosing a headline. Keep the original receipt ledger."""
        if not project.get('episodes') or 'storyboards' not in project:
            return
        result['index']=sum(not text_completion.needs_board(project,e['id']) for e in project['episodes'])
        jobs=self.store.state.get('jobs',{})
        from .text_atomic import restore_stopped_boards
        restore_stopped_boards(result,project,jobs)
        resolved={}
        for jid in _flow_job_ids(result):
            job=jobs.get(jid)
            if (job and job.get('kind')=='storyboard' and job.get('project_id')==result['project_id']
                    and job.get('status') in ('UNKNOWN','FAILED','SUCCEEDED','NEEDS_USER_ACTION','CANCELLED')
                    and self._storyboard_job_applied(project,job)):
                resolved[jid]=job
        if not resolved:
            return
        if result.get('job_id') in resolved:
            result['job_id']=None
        result['job_ids']=[jid for jid in result.get('job_ids',[]) if jid not in resolved]
        error=result.get('error')
        if (error and (any(error==job.get('error') or
                           (_filtered_board(job) and error==_filtered_board_notice(job['episode_id']))
                           for job in resolved.values())
                or (not _flow_job_ids(result) and error in (_RETRY_REMAINDER,_BOARD_REMAINDER)))):
            result['error']=None

    def _view(self, flow):
        result = copy.deepcopy(flow)
        from .dialogue_rounds import progress
        project=self.store.state.get('projects',{}).get(flow['project_id'])
        deferred=self._deferred_expansions(flow,project)
        result['expansion_retry_options']=[{'episode_id':eid,'missing_segment_ids':segments,
            'used':flow.get('auto_expansion_repairs',{}).get(eid,0),'limit':self._repair_budget(flow,eid)}
            for eid,segments in deferred.items()]
        result['expansion_budget_pause']=self._budget_pause(flow)
        result['expansion_can_continue_others']=bool(result['expansion_budget_pause'] and
            (flow.get('error') or '').endswith('已保存结果可继续使用。') and
            flow.get('index',0)+len(deferred)<(project or {}).get('_episode_count',len((project or {}).get('episodes',[]))))
        if project:result['draft_progress']=progress(project,flow)
        from .continuous_text import enabled as continuous
        if project and continuous(flow):
            result['project_version']=project.get('version',flow.get('version'))
            result['episode_count']=project.get('_episode_count',len(project.get('episodes',[])))
        # Media can be started independently after the text coordinator pauses.
        # Report it separately without changing the persisted coordinator stage.
        result['active_media'] = {
            kind: {status.lower(): sum(1 for j in self.store.state.get('jobs', {}).values()
                      if j.get('project_id') == flow['project_id']
                      and j.get('kind') == 'media_' + kind
                      and j.get('status') == status) for status in ('QUEUED', 'RUNNING')}
            for kind in ('image', 'video', 'export', 'poll')
        }
        queue_state = getattr(self.engine, 'queue_state', lambda project_id: {})
        result['queue_paused'] = bool(queue_state(flow['project_id']).get('paused'))
        worker_status = getattr(self.engine, 'worker_status', None)
        if callable(worker_status):
            worker=worker_status();result['worker_available'] = bool(worker.get('available'))
            runtime=self.store.state.get('workbench',{}).get('worker_runtime') or {}
            held=runtime.get('held_projects') or {}
            result['worker_held']=bool(result['worker_available'] and (worker.get('owner') or {}).get('owner_id')==runtime.get('owner_id') and flow['project_id'] in held and held[flow['project_id']]==queue_state(flow['project_id']).get('revision',0))
        if flow.get('stage')=='storyboard' and flow.get('status')=='PAUSED':
            self._project_paused_boards(result,project or {})
        view_ids=_flow_job_ids(result) if flow.get('stage') in ('storyboard','video_prompts') else []
        job = self.store.state.get('jobs', {}).get(result.get('job_id')) or {}
        if not job and result.get('job_ids'):
            jobs=[self.store.state.get('jobs',{}).get(jid,{}) for jid in result['job_ids']]
            priority={'UNKNOWN':0,'NEEDS_USER_ACTION':1,'FAILED':2,'RUNNING':3,'QUEUED':4,'SUCCEEDED':5}
            approved=set(flow.get('unknown_retry_approved_ids',[]))|set(flow.get('failed_retry_approved_ids',[]))
            attention=[j for j in jobs if j and j.get('id') not in approved]
            job=min(attention or [j for j in jobs if j],key=lambda j:priority.get(j.get('status'),2),default={})
            if job:result['job_id']=job['id']
        if flow.get('stage') in ('storyboard','video_prompts'):
            rows=[self.store.state.get('jobs',{}).get(jid) for jid in view_ids]
            project=self.store.state.get('projects',{}).get(flow['project_id'],{})
            if flow.get('stage')=='storyboard' and flow.get('status')=='PAUSED':
                held=[j for j in rows if _filtered_board(j)]
                if held and (not result.get('error') or any(result['error'] in
                        (j.get('error'),_filtered_board_notice(j['episode_id'])) for j in held)):
                    result['error']=' '.join(j['episode_id']+' '+job_notice(j) for j in held)+' 原回执已保留，未重发。'
                    unknown=[j['episode_id'] for j in rows if j and j.get('status')=='UNKNOWN' and j.get('episode_id')]
                    if unknown:result['error']+='、'.join(unknown)+' 结果待确认，未重发。'
            from .storyboard_expansion import public_stage
            result['episode_jobs']=[{'job_id':j['id'],'episode_id':j.get('episode_id'),'kind':j.get('kind'),'status':j['status'],'stage':public_stage(j)} for j in rows if j]
            result['unknown_retry_pending_jobs']=[{'job_id':j['id'],'episode_id':j.get('episode_id')} for j in rows if j and j['status']=='UNKNOWN' and
                j['id'] not in flow.get('unknown_retry_approved_ids',[]) and not self._episode_job_applied(project,j)]
            if (flow.get('status')=='PAUSED' and flow.get('batch_stopped_job_id')
                    and flow.get('error')==_RETRY_REMAINDER):
                from .text_atomic import stop_notice
                result['error']=stop_notice(flow,rows) or result.get('error')
            if (flow.get('stage')=='video_prompts' and flow.get('status')=='PAUSED'
                    and flow.get('error')=='项目已被修改，请检查分镜后继续。'
                    and result['unknown_retry_pending_jobs'] and project.get('episodes')
                    and self._only_background_prompt_revisions(project,flow.get('version'),rows,require_stream=True)):
                # Old pauses retain their audit record and retry permissions.
                # Show the outstanding scopes without reactivating the run.
                from .storyboard_expansion import missing_segments
                notes=[]
                for item in result['unknown_retry_pending_jobs']:
                    pending=self.store.state['jobs'][item['job_id']]
                    eid=item['episode_id']
                    scope=set(pending.get('segment_ids') or [])
                    missing=scope.intersection(missing_segments(project,eid))
                    if not missing:continue
                    diagnostic=(pending.get('artifacts') or {}).get('diagnostic') or {}
                    reason=('响应流中断' if diagnostic.get('category')=='incomplete_stream'
                            else '连接中断，未收到正文' if not pending.get('raw') and diagnostic.get('category')=='connection_error'
                            else '结果待确认')
                    notes.append(f'{eid} {reason}，已保存 {len(scope)-len(missing)}/{len(scope)} 段，待补 {len(missing)} 段。')
                if notes:result['error']=' '.join(notes)+' 原回执已保留，计费情况待确认。'
        if self._graph_prompt_stage(flow):
            from .prompt_graph_resume import progress as graph_progress, pause_message
            total = project.get('_episode_count', len(project.get('episodes', [])))
            summary, blocked_jobs, counts = graph_progress(self.store.connection, flow, total)
            result.update(index=summary['completed'], expansion_progress=summary)
            result['episode_jobs'] = [
                {**item, 'stage': 'failed' if item['status']=='FAILED' else 'unknown'}
                for item in sorted(blocked_jobs.values(),key=lambda item: item.get('episode_id') or '')
                if item['status'] in ('FAILED','UNKNOWN')
            ]
            result['unknown_retry_pending_jobs'] = [
                {'job_id':j['job_id'],'episode_id':j['episode_id']} for j in result['episode_jobs']
                if j['status']=='UNKNOWN'
            ]
            if flow.get('status')=='PAUSED' and counts:
                result['error']=pause_message(counts)
        from .storyboard_expansion import public_stage
        result['job_stage'] = public_stage(job)
        result['job_status'] = job.get('status')
        result['job_error'] = job_notice(job) or job.get('error')
        if (flow.get('status')=='PAUSED' and job.get('status')=='FAILED'
                and self._catalog_can_resume(flow,job)):
            result['error']='恢复资产规划时会先复用回执，必要时重新请求，可能产生费用。'
        from .catalog_reference_repair import is_reference_failure
        if flow.get('status')=='PAUSED' and self._is_catalog_format_failure(flow,job) and is_reference_failure(job):
            result['error']='点「恢复流程」只修复有问题的引用，已暂存的资产会保留。'
        if (project and flow.get('status')=='PAUSED' and self._catalog_can_resume(flow,job)
                and self._catalog_retry_exhausted(job) and not flow.get('catalog_two_batches')):
            if (not project.get('assets') and not project.get('_asset_count')
                  and not project.get('planning_staging') and not project.get('_has_catalog_staging')
                  and project.get('_episode_count',len(project.get('episodes',[])))>1):
                result['catalog_retry_action']='split'
        if flow.get('status')=='PAUSED' and _pending_single_receipt(flow,job):
            batch=job.get('batch_episode_ids') or []
            label=TASKS[job['kind']].label
            if batch:
                label+=' '+(batch[0] if len(batch)==1 else batch[0]+'–'+batch[-1])
            if not result.get('catalog_retry_action'):
                result['unknown_retry_pending_jobs']=[{'job_id':job['id'],'episode_id':label}]
            diagnostic=(job.get('artifacts') or {}).get('diagnostic') or {}
            status=('连接在收到响应头前中断，未收到正文。'
                    if not job.get('raw') and diagnostic.get('phase')=='connect_or_wait_headers'
                    else '原请求结果未决。')
            result['error']=label+' '+status+'核对回执后可接续流程，重发需另行确认。'
        if project and flow.get('status')=='PAUSED' and continuous(flow):
            # A view of a pre-upgrade pause may lack the durable marker. Never
            # allow a concurrent content/format failure to mask the account hold.
            from .text_provider_state import hold, account_failure, QUOTA
            for jid in _flow_job_ids(result):
                failed=self.store.state.get('jobs',{}).get(jid)
                if account_failure(failed) and hold(result,project,failed):
                    result.pop('catalog_retry_action',None)
                    if account_failure(failed)==QUOTA:break
        if job.get('status')=='RUNNING' and hasattr(self.engine,'_public_job'):
            result['job_worker_disconnected']=self.engine._public_job(job).get('worker_disconnected',False)
        cap=active_capacity(self.store)
        missing=[]
        if not (cap.get('input_tokens') or cap.get('context_tokens')):missing.append('输入容量')
        if not cap.get('output_tokens'):missing.append('输出容量')
        result['input_budget']=capacity_budget(cap)
        result['input_budget_unit']='estimated_tokens' if (cap.get('input_tokens') or cap.get('context_tokens')) else 'utf8_bytes'
        result['capacity_note']=(('按已配置输入预算分批，资产目录单批最多 8 集。' if known_input(cap) else '模型输入容量未填写，按估算预算分批，资产目录单批最多 8 集。') if missing and flow.get('text_mode')=='real' else '')
        return result

    def start(self, project_id, expected_version, *, catalog_two_batches=False, langgraph_enabled=False,
              production_entry=False):
        if type(catalog_two_batches) is not bool:
            raise FlowError('PLAN_BATCH_SIZE_INVALID','目录分批设置无效。',422)
        if type(langgraph_enabled) is not bool:
            raise FlowError('LANGGRAPH_MODE_INVALID','文本续跑设置无效。',422)
        if hasattr(self.store,'project_write') and not getattr(getattr(self.store.lock,'local',None),'depth',0):
            with self.store.project_write(project_id):
                self.store.load_text_jobs(project_id)
                return self.start(project_id,expected_version,catalog_two_batches=catalog_two_batches,
                                  langgraph_enabled=langgraph_enabled,production_entry=production_entry)
        with self.store.lock:
            p = self.store.project(project_id)
            from .project_text_route import require
            require(self.store.connection,project_id,'auto')
            self.store.expected(p, {'expected_version': expected_version})
            from .continuous_text import POLICY as RUN_POLICY
            # Both the workspace and its continuation page start the same
            # coordinator for a freshly imported production draft.
            if production_entry and p.get('text_run_policy')==RUN_POLICY:
                langgraph_enabled=False
            if langgraph_enabled:
                from .langgraph_runtime import activate
                if not activate():
                    raise FlowError('LANGGRAPH_UNAVAILABLE','本机文本续跑组件尚未安装。',503)
            if any(f['project_id'] == project_id and f['status'] in ('ACTIVE', 'PAUSED', 'REVIEW') for f in self._flows().values()):
                raise FlowError('AUTO_FLOW_EXISTS', '项目已有未结束的自动流程。', 409)
            fid = uuid.uuid4().hex
            text_mode = self.engine.provider.profile().get('mode')
            if text_mode not in ('real', 'fixture'):
                raise FlowError('AUTO_MODE_INVALID', '无法确认文本执行模式。', 422)
            flow = {'id': fid, 'project_id': project_id, 'status': 'ACTIVE', 'stage': 'plan' if p.get('draft', {}).get('confirmed') and not p.get('draft', {}).get('source_stale') else 'draft',
                    'index': 0, 'job_id': None, 'version': p['version'], 'error': None, 'created_at': time.time(), 'text_mode': text_mode}
            if catalog_two_batches:
                flow['catalog_two_batches']=True
            if langgraph_enabled:
                flow['langgraph_enabled']=True
            from .text_atomic import POLICY
            if production_entry and p.get('text_batch_policy')==POLICY and flow['stage']=='plan' and not langgraph_enabled:
                flow['batch_policy']=POLICY
                if p.get('text_run_policy')==RUN_POLICY:
                    flow['run_policy']=RUN_POLICY
                else:
                    flow['confirm_unknown_retries']=True
            active=[j for j in self.store.state['jobs'].values() if j.get('project_id')==project_id and j.get('kind')=='arrange' and j.get('status') in ('QUEUED','RUNNING')]
            if active:
                job=active[0]
                if len(active)!=1 or job.get('base_version')!=p['version'] or job.get('input_snapshot',{}).get('source')!=p.get('source') or job.get('provider_identity',{}).get('mode')!=text_mode:
                    raise FlowError('AUTO_DRAFT_JOB_MISMATCH','已有整理任务的输入或执行模式已变化，请先处理当前任务。',409)
                flow.update(stage='draft',job_id=job['id'])
            self._flows()[fid] = flow
            self.store.save()
            return self._view(flow)

    def _load_view_state(self,project_id,flow=None):
        db=self.store.connection;state=self.store.state
        legacy_pause=flow and self._budget_pause(flow) and not flow.get('expansion_deferred')
        if flow and not legacy_pause:
            # The task card needs counts and state, never the full draft,
            # candidate projection, source history or storyboard corpus.
            row=db.execute("""SELECT json_object('id',id,'version',version,'deleted_at',json_extract(document,'$.deleted_at'),
                '_episode_count',json_array_length(document,'$.episodes'),
                '_asset_count',json_array_length(document,'$.assets'),
                '_has_catalog_staging',coalesce(json_type(document,'$.planning_staging.frozen')='object',0),
                'source',json_object('text',json_extract(document,'$.source.text')),
                'draft',json_object('confirmed',json_extract(document,'$.draft.confirmed')),
                'draft_review_progress',json_extract(document,'$.draft_review_progress'),
                'draft_staging',json_remove(json_extract(document,'$.draft_staging'),
                    '$.independent_review.candidate','$.independent_review.repair_decisions',
                    '$.independent_review.repair_attempts_history','$.source_span_prefix',
                    '$.translation.candidate')) document FROM projects WHERE id=?""",(project_id,)).fetchone()
        else:row=db.execute('SELECT document FROM projects WHERE id=?',(project_id,)).fetchone()
        if row:state['projects'][project_id]=json.loads(row['document'])
        self.store.project(project_id)
        row=db.execute("SELECT value FROM meta WHERE key='controls'").fetchone()
        state['controls']=json.loads(row['value']) if row else {}
        for jid in [jid for jid,item in state['jobs'].items() if item.get('project_id')==project_id]:state['jobs'].pop(jid,None)
        for row in db.execute("SELECT id,project_id,status,kind FROM jobs WHERE project_id=? AND status IN ('QUEUED','RUNNING') AND kind IN ('media_image','media_video','media_export','media_poll')",(project_id,)):
            state['jobs'][row['id']]=dict(row)
        from .text_atomic import stopped_board_ids
        extra=stopped_board_ids(flow,db)
        ids=(_flow_job_ids(flow) if flow else [])+extra
        for jid in ids:
            # Live cards need lease and ledger data but no input snapshot. Keep
            # terminal receipts intact for all recovery and approval checks.
            row=db.execute(self.store.JOB_WORKSPACE_SUMMARY_SELECT+""" WHERE j.id=? AND j.status IN ('QUEUED','RUNNING')
                AND json_extract(nullif(s0.public_document,''),'$.id')=j.id""",(jid,)).fetchone()
            if not row:row=db.execute(self.store.JOB_SELECT+' WHERE j.id=?',(jid,)).fetchone()
            if row:state['jobs'][jid]=self.store.decode_job(row)
        if (flow and flow.get('stage')=='storyboard' and flow.get('status')=='PAUSED'
                and ids and (extra or flow.get('version')!=state['projects'][project_id].get('version')
                             or any(state['jobs'].get(jid,{}).get('status')=='UNKNOWN' for jid in ids))):
            # A local save advances the project but not the paused coordinator.
            # Load only the evidence used by needs_board and the receipt comparison.
            current=state['projects'][project_id]
            row=db.execute("""SELECT json_object(
                'episodes',(SELECT json_group_array(json_object('id',json_extract(value,'$.id')))
                            FROM json_each(document,'$.episodes')),
                'visual_style',json_extract(document,'$.visual_style'),
                'visual_style_revision',coalesce(json_extract(document,'$.visual_style_revision'),1),
                'storyboard_compatible_versions',coalesce(json_extract(document,'$.storyboard_compatible_versions'),json('{}')),
                'storyboards',coalesce(json_extract(document,'$.storyboards'),json('{}')),
                'draft',json_extract(document,'$.draft.confirmed_version')) evidence
                FROM projects WHERE id=?""",(project_id,)).fetchone()
            evidence=json.loads(row['evidence'])
            current.setdefault('draft',{})['confirmed_version']=evidence.pop('draft')
            current.update(evidence)
        elif (flow and flow.get('stage')=='video_prompts'
                and any(state['jobs'].get(jid,{}).get('status')=='UNKNOWN'
                        and jid not in flow.get('unknown_retry_approved_ids',[]) for jid in ids)):
            # This exceptional safety check compares an unknown request with
            # currently applied boards/expansions. Preserve that predicate;
            # ordinary task-card polling never needs this current context.
            row=db.execute("""SELECT json_remove(document,'$.source_history','$.draft_history',
                '$.draft_staging_history','$.planning_staging_history','$.assets_history') document
                FROM projects WHERE id=?""",(project_id,)).fetchone()
            if row:state['projects'][project_id]=json.loads(row['document'])

    @contextmanager
    def _flow_read(self):
        scoped=hasattr(self.store,'read_context') and not getattr(self.store.lock.local,'depth',0)
        with (self.store.read_context() if scoped else self.store.lock):
            if scoped:
                row=self.store.connection.execute("SELECT value FROM meta WHERE key='workbench'").fetchone()
                self.store.state['workbench']=json.loads(row['value']) if row else {}
            yield scoped

    def get(self, flow_id):
        with self._flow_read() as scoped:
            flow = self._flows().get(flow_id)
            if not flow:
                raise FlowError('NOT_FOUND', '自动流程不存在。', 404)
            if scoped:self._load_view_state(flow['project_id'],flow)
            return self._view(flow)

    def for_project(self, project_id):
        with self._flow_read() as scoped:
            if not scoped:self.store.project(project_id)
            matches = [f for f in self._flows().values() if f['project_id'] == project_id]
            active = [f for f in matches if f['status'] in ('ACTIVE', 'PAUSED', 'REVIEW')]
            candidates = active or matches
            flow=max(candidates, key=lambda f: (f.get('created_at', 0), f['id'])) if candidates else None
            if scoped and flow:self._load_view_state(project_id,flow)
            elif scoped and not self.store.connection.execute('SELECT 1 FROM projects WHERE id=?',(project_id,)).fetchone():
                raise FlowError('NOT_FOUND','项目不存在。',404)
            return self._view(flow) if flow else None

    def restart_draft(self, flow_id, expected_version):
        """Explicitly rerun the draft from the original source, retaining prior receipts."""
        with self.store.lock:
            flow=self._flows().get(flow_id)
            if not flow:raise FlowError('NOT_FOUND','自动流程不存在。',404)
            p=self.store.project(flow['project_id']);self.store.expected(p,{'expected_version':expected_version})
            queue=self.engine.queue_state(p['id'])
            if not queue.get('scope_paused') or queue.get('running') or queue.get('queued'):
                raise FlowError('AUTO_RESTART_BUSY','请先暂停本项目并等待当前任务结束。',409)
            if p.get('draft_staging'):
                self.store.checkpoint(p,'restart_draft_staging')
                p.setdefault('draft_staging_history',[]).append({**p.pop('draft_staging'),'status':'restarted'})
            flow.setdefault('draft_restart_history',[]).append({'stage':flow.get('stage'),'job_id':flow.get('job_id'),
                'job_ids':copy.deepcopy(flow.get('job_ids',[])),'project_version':p['version'],'created_at':time.time()})
            count=flow.get('draft_restart_count',0)+1
            flow.update(status='ACTIVE',stage='draft',index=0,batch=0,job_id=None,job_ids=[],version=p['version'],error=None,
                force_draft_regeneration=True,draft_restart_count=count,accepted_results=0,retry_count=flow.get('retry_count',0)+1)
            for key in ('plan_phase','storyboard_input_sha256','relationship_repair_pending_ids','relationship_retry_batch_size','auto_prompt_source_job_id',
                        'auto_relationship_source_job_id','auto_prop_source_job_id','auto_catalog_repairs','auto_draft_repairs',
                        'manual_catalog_repair_source_id'):
                flow.pop(key,None)
            self.store.save();return self._view(flow)

    @staticmethod
    def _catalog_can_resume(flow, job):
        return (flow.get('stage') == 'plan' and flow.get('plan_phase') == 'catalog'
                and job.get('kind') == 'plan_catalog'
                and not (set(flow.get('job_ids') or ()) - {job.get('id')})
                and (job.get('status') == 'UNKNOWN'
                     or (job.get('status') == 'FAILED' and job.get('service_retry_exhausted'))))

    @staticmethod
    def _failed_whole_catalog_batch(flow, job):
        from .response_repair import provider_blocked
        request=job.get('request') or {}
        original=request.get('original_request') or request
        return (flow.get('stage')=='plan' and flow.get('plan_phase')=='catalog'
                and job.get('project_id')==flow['project_id'] and job.get('kind')=='plan_catalog'
                and job.get('status')=='FAILED' and job.get('stage')=='response_format'
                and bool(job.get('batch_episode_ids')) and bool(job.get('raw'))
                and (original.get('payload') or {}).get('task')=='plan_catalog'
                and not (job.get('catalog_reconcile') or job.get('catalog_review_only')
                         or request.get('catalog_gap_contract') or original.get('catalog_wardrobe_finalize')
                         or request.get('catalog_wardrobe_finalize') or AutoWorkflow._is_catalog_review(job))
                and not provider_blocked(job))

    def _recover_catalog_batch(self, flow, p, job):
        """Both automatic advancement and explicit resume first try the retained receipt."""
        frozen=(p.get('planning_staging') or {}).get('frozen') or {}
        if (flow.get('job_ids') or flow.get('job_id')!=job['id']
                or set(job['batch_episode_ids']).intersection(frozen.get('source_versions') or {})):
            raise FlowError('CATALOG_BATCH_INPUT_CHANGED','该批次已有结果或其他任务正在处理。',409)
        from .catalog_task_contract import replaces_catalog_rerun
        def publish(source):
            try:
                self.engine.reassemble_plan(p['id'],{'expected_version':p['version'],
                    'source_job_id':source['id'],'_compact_result':True})
            except FlowError as exc:
                if exc.code not in ('PLAN_STILL_INVALID','PLAN_NOT_REASSEMBLABLE'):
                    raise
                return False
            flow.update(status='ACTIVE',version=p['version'],error=None)
            return True

        if publish(job):
            return True
        prefix=f"auto:{flow['id']}:catalog-batch-rerun:"
        rid=str(job.get('request_id') or '')
        if not rid.startswith(prefix):
            return False
        parent=rid[len(prefix):]
        if not parent or ':' in parent:
            return False
        if parent not in self.store.state['jobs'] and hasattr(self.store,'load_scoped_jobs'):
            self.store.load_scoped_jobs(project_id=p['id'],ids=[parent])
        previous=self.store.state['jobs'].get(parent)
        if not replaces_catalog_rerun(flow,job,previous):
            return False
        return publish(previous)

    def _recover_wardrobe_final(self, flow, p, job):
        from .catalog_wardrobe_recovery import first_request_id, previous_attempt

        if not self.engine._reassembly_matches(job):
            raise FlowError('INPUT_CHANGED','原稿或冻结目录已变化，无法接续全剧服装回执。',409)
        readonly = getattr(self.store.lock.local,'readonly_job_ids',None)
        if readonly is not None:
            readonly.add(job['id'])

        def publish(source):
            if not source.get('raw'):
                return False
            try:
                self.engine.reassemble_plan(p['id'], {'expected_version':p['version'],
                    'source_job_id':source['id'],'_compact_result':True})
            except FlowError as exc:
                if exc.code != 'PLAN_STILL_INVALID':
                    raise
                return False
            flow.update(status='ACTIVE',version=p['version'],error=None)
            return True

        if publish(job):
            return True
        rid = first_request_id(flow, job)
        if not rid:
            return False
        source_id = self.store.state['requests'].get(p['id'] + ':' + rid)
        if not source_id:
            return False
        jobs = self.store.state['jobs']
        if source_id not in jobs:
            self.store.load_scoped_jobs(project_id=p['id'],ids=[source_id])
        if readonly is not None:
            readonly.add(source_id)
        source = jobs.get(source_id) or {}
        return bool(previous_attempt(flow,job,source) and self.engine._reassembly_matches(source) and publish(source))

    def _rerun_whole_catalog_batch(self, flow, p, old):
        staging=p.get('planning_staging') or {}
        episodes=old['batch_episode_ids']
        completed=(staging.get('frozen') or {}).get('source_versions') or {}
        if (set(episodes)&completed.keys() or staging.get('catalog_continuation')
                or not self.engine._reassembly_matches(old)):
            raise FlowError('CATALOG_BATCH_INPUT_CHANGED',
                            '该批次的原稿或暂存目录已变化，无法直接完整重跑。',409)
        rid=f'auto:{flow["id"]}:catalog-batch-rerun:{old["id"]}'
        submitted=self._start_job(p['id'],{'kind':'plan_catalog','batch_episode_ids':episodes,
            'expected_version':p['version'],'catalog_scope_only':True,'request_id':rid})
        flow.pop('auto_catalog_repairs',None)
        flow.pop('manual_catalog_repair_source_id',None)
        flow.update(status='ACTIVE',job_id=submitted['job']['id'],version=submitted['project']['version'],error=None)

    @staticmethod
    def _catalog_retry_exhausted(job):
        from .transient_retry import interrupted_response
        diagnostic=(job.get('artifacts') or {}).get('diagnostic') or {}
        return bool(job.get('status')=='UNKNOWN' and job.get('kind')=='plan_catalog'
                    and job.get('service_retry_exhausted') and interrupted_response(diagnostic))

    def restart_plan_batched(self, flow_id, expected_version, relationship_batch_size=20, discard_staging=False, catalog_batch_size=None,
                             *, catalog_two_batches=False, retry_unknown_job_id=None, accept_duplicate_charge=False):
        """Start a new full plan without consuming any failed plan result."""
        if hasattr(self.store,'project_write') and not getattr(getattr(self.store.lock,'local',None),'depth',0):
            pid=self._scoped_flow_project(flow_id)
            with self.store.project_write(pid):
                self._load_flow_jobs(flow_id,pid)
                return self.restart_plan_batched(flow_id,expected_version,relationship_batch_size,discard_staging,catalog_batch_size,
                    catalog_two_batches=catalog_two_batches,retry_unknown_job_id=retry_unknown_job_id,accept_duplicate_charge=accept_duplicate_charge)
        with self.store.lock:
            flow=self._flows().get(flow_id)
            if not flow:raise FlowError('NOT_FOUND','自动流程不存在。',404)
            p=self.store.project(flow['project_id']);self.store.expected(p,{'expected_version':expected_version})
            old=self.store.state.get('jobs',{}).get(flow.get('job_id')) or {}
            if type(catalog_two_batches) is not bool or (catalog_two_batches and catalog_batch_size is not None):
                raise FlowError('PLAN_BATCH_SIZE_INVALID','目录分批设置无效。',422)
            split_interrupted=(catalog_two_batches and len(p.get('episodes',[]))>1
                and self._catalog_retry_exhausted(old))
            if split_interrupted and (retry_unknown_job_id!=old['id'] or accept_duplicate_charge is not True):
                raise FlowError('AUTO_RETRY_CONFIRM_REQUIRED','请先核对原请求结果与计费，再确认分批重新生成。',409)
            paused=flow.get('status')=='PAUSED' or (flow.get('status')=='ACTIVE' and self.engine.queue_state(p['id']).get('paused'))
            if not paused or flow.get('stage')!='plan' or old.get('kind') not in ('plan','plan_catalog','plan_rel_batch') or (old.get('status')!='FAILED' and not split_interrupted):
                raise FlowError('PLAN_RESTART_INVALID','当前不是可完整重跑的失败规划任务。',409)
            if p.get('assets') or (p.get('planning_staging') and discard_staging is not True) or not p.get('draft',{}).get('confirmed'):
                raise FlowError('PLAN_RESTART_INPUT_CHANGED','当前项目已有资产或规划暂存，不能按空目录重跑。',409)
            if type(relationship_batch_size) is not int or not 1<=relationship_batch_size<=100:
                raise FlowError('PLAN_BATCH_SIZE_INVALID','关系批次大小无效。',422)
            if catalog_batch_size is not None and (type(catalog_batch_size) is not int or not 1<=catalog_batch_size<=100):
                raise FlowError('PLAN_BATCH_SIZE_INVALID','目录批次大小无效。',422)
            if any(j.get('project_id')==p['id'] and j.get('status') in ('QUEUED','RUNNING') for j in self.store.state.get('jobs',{}).values()):
                raise FlowError('PLAN_RESTART_BUSY','当前项目仍有任务执行，暂不能重跑。',409)
            if discard_staging is True:
                for key in ('planning_staging','prop_selection','prop_evidence_staging'):p.pop(key,None)
            flow['retry_job_ids']=list(dict.fromkeys(flow.get('retry_job_ids',[])+[old['id']]))
            if split_interrupted:
                flow.setdefault('retry_authorizations',[]).append({'source_job_id':old['id'],
                    'accepted_duplicate_charge':True,'created_at':time.time(),'project_version':p['version']})
            flow.update(status='ACTIVE',stage='plan',plan_phase='catalog',index=0,batch=0,job_id=None,job_ids=[],
                version=p['version'],error=None,retry_count=flow.get('retry_count',0)+1,accepted_results=0,
                fresh_plan_no_failed_reuse=True,relationship_batch_size=relationship_batch_size)
            if catalog_batch_size is not None:flow['catalog_batch_size']=catalog_batch_size
            else:flow.pop('catalog_batch_size',None)
            if catalog_two_batches:flow['catalog_two_batches']=True
            else:flow.pop('catalog_two_batches',None)
            for key in ('relationship_repair_pending_ids','relationship_retry_batch_size','auto_relationship_source_job_id','auto_catalog_repairs',
                        'auto_relationship_recoveries','auto_prop_source_job_id','auto_prop_repairs',
                        'manual_catalog_repair_source_id','catalog_prefix_recoveries'):
                flow.pop(key,None)
            self.store.save();return self._view(flow)

    def regenerate_catalog_from_checkpoint(self, flow_id, expected_version, source_job_id):
        """Discard an invalid catalog batch and later staging; replay none of its output."""
        with self.store.lock:
            flow=self._flows().get(flow_id)
            if not flow:raise FlowError('NOT_FOUND','自动流程不存在。',404)
            p=self.store.project(flow['project_id']);self.store.expected(p,{'expected_version':expected_version})
            if not self.engine.queue_state(p['id']).get('paused') or flow.get('stage')!='plan' or flow.get('plan_phase') not in ('catalog','props','relationships') or not flow.get('fresh_plan_no_failed_reuse'):
                raise FlowError('CATALOG_RESTART_INVALID','需要先暂停当前项目的完整目录规划。',409)
            if p.get('assets') or any(j.get('project_id')==p['id'] and j.get('status') in ('QUEUED','RUNNING') for j in self.store.state.get('jobs',{}).values()):
                raise FlowError('CATALOG_RESTART_BUSY','项目已有正式资产或任务尚未结束。',409)
            job=self.store.state.get('jobs',{}).get(source_job_id) or {};snapshot=job.get('input_snapshot') or {};checkpoint=snapshot.get('planning_staging') or {}
            frozen=checkpoint.get('frozen') or {};current=(p.get('planning_staging') or {}).get('frozen') or {}
            from .planning_batches import digest
            if (job.get('project_id')!=p['id'] or job.get('kind')!='plan_catalog' or job.get('status')!='SUCCEEDED'
                or not str(job.get('request_id','')).startswith('auto:'+flow_id+':') or not frozen.get('catalog')
                or snapshot.get('draft',{}).get('confirmed_version')!=p.get('draft',{}).get('confirmed_version')
                or frozen.get('catalog_sha256')!=digest(frozen.get('catalog'))
                or not set(frozen.get('source_versions',{})).issubset(current.get('source_versions',{}))
                or not set(job.get('batch_episode_ids') or []).issubset(current.get('source_versions',{}))):
                raise FlowError('CATALOG_CHECKPOINT_INVALID','无法确认该批次之前的目录快照。',409)
            p['planning_staging']=copy.deepcopy(checkpoint)
            for key in ('prop_selection','prop_evidence_staging'):p.pop(key,None)
            flow['retry_job_ids']=list(dict.fromkeys(flow.get('retry_job_ids',[])+[source_job_id]))
            flow.update(status='ACTIVE',stage='plan',plan_phase='catalog',index=0,batch=0,job_id=None,job_ids=[],
                version=p['version'],error=None,retry_count=flow.get('retry_count',0)+1,accepted_results=0)
            for key in ('auto_catalog_repairs','auto_relationship_source_job_id','relationship_repair_pending_ids','relationship_retry_batch_size',
                        'manual_catalog_repair_source_id'):
                flow.pop(key,None)
            self.store.save();return self._view(flow)

    def _unresolved_reference_batches(self, p):
        """Find staged batches with explicit missing technical image references."""
        staging=p.get('planning_staging') or {};frozen=staging.get('frozen') or {}
        batches=staging.get('batches') or []
        candidate=None
        from .planning_batches import slice_relationship_batch
        affected=[]
        for batch in batches:
            entries=(batch.get('relationships') or {}).get('episodes',{})
            ids=[]
            for eid,entry in entries.items():
                if not entry.get('unresolved'):continue
                declared=any(isinstance(x,dict) and x.get('kind') in ('MISSING_CHARACTER','MISSING_LOOK','MISSING_LOCATION','MISSING_GROUP') for x in entry.get('unresolved',[]))
                if not declared:
                    # Current requests already name the exact missing kind. Only
                    # older free-text receipts need a full project validator.
                    if candidate is None:
                        candidate=copy.deepcopy(p)
                        candidate['assets']=copy.deepcopy(frozen.get('catalog') or [])
                        candidate['relationships']={'episodes':{k:copy.deepcopy(v) for b in batches
                            for k,v in (b.get('relationships') or {}).get('episodes',{}).items()}}
                        candidate['relationship_binding']=self.engine._binding(candidate)
                    issues=self.engine.validation(candidate,eid).get('issues',[])
                    if not any(x.get('severity')=='error' and x.get('code') in ('LOOK_REQUIRED','LOCATION_REFERENCE') for x in issues):
                        continue
                ids.append(eid)
            if ids:affected.append(slice_relationship_batch(batch,ids))
        return affected

    @staticmethod
    def _missing_relationship_episodes(p):
        staging=p.get('planning_staging') or {};frozen=staging.get('frozen') or {}
        expected=set((frozen.get('source_versions') or {}).keys())
        done={eid for batch in staging.get('batches',[]) for eid in (batch.get('source_versions') or {})}
        return expected-done

    @staticmethod
    def _confirmed_missing_look_batches(p,batches):
        from .missing_look import catalog_missing_look_requirements
        from .planning_batches import slice_relationship_batch
        ids=[eid for batch in batches for eid in batch.get('source_versions',{})]
        wanted={row['episode_id'] for row in catalog_missing_look_requirements(p.get('planning_staging') or {},ids)}
        return [slice_relationship_batch(batch,set(batch['source_versions']) & wanted)
                for batch in batches if set(batch['source_versions']) & wanted]

    def _retry_one_relationship(self, flow, p, job):
        if (
            not self._graph_enabled(flow)
            or flow.get('plan_phase') != 'relationships'
            or job.get('kind') != 'plan_rel_batch'
            or job.get('status') != 'FAILED'
            or job.get('stage') != 'response_format'
            or not job.get('raw')
            or not self.engine._reassembly_matches(job)
        ):
            return False
        missing = self._missing_relationship_episodes(p)
        requested = [eid for eid in job.get('batch_episode_ids', []) if eid in missing]
        attempts = flow.setdefault('relationship_single_retries', {})
        eid = next((eid for eid in requested if not attempts.get(eid)), None)
        if not eid:
            return False
        body = {'kind': 'plan_rel_batch', 'batch_episode_ids': [eid],
                'expected_version': p['version'], 'auto_repair_of_job_id': job['id'],
                'request_id': 'relationship-scope:' + flow['id'] + ':' + eid}
        reply = self._start_job(p['id'], body)
        attempts[eid] = reply['job']['id']
        flow['relationship_repair_pending_ids'] = list(dict.fromkeys([
            *flow.get('relationship_repair_pending_ids', []), *requested]))
        flow.pop('auto_relationship_source_job_id', None)
        flow.update(job_id=reply['job']['id'], version=reply['project']['version'], error=None)
        return True

    def _submit_catalog_reconcile(self,flow,p,batches,*,retry_job=None,manual_restart=False):
        ids=[eid for b in batches for eid in b.get('source_versions',{})]
        if not ids or len(ids)!=len(set(ids)):raise FlowError('CATALOG_RECONCILE_SCOPE','受影响的集数为空或重复。',409)
        from .catalog_gap_closure import CONTRACT, BATCH_POLICY, MAX_BATCH_GAPS, resolve_retry_id, select_gap_batch, scoped_targets, targets
        staging=p.get('planning_staging') or {}
        try:pending=targets(staging,ids,remaining=True)
        except ValueError as exc:raise FlowError('CATALOG_RECONCILE_SCOPE',str(exc),422) from exc
        if not pending:raise FlowError('CATALOG_RECONCILE_SCOPE','没有待处理的目录缺项。',422)
        # A retry budget belongs to the same object at the same source
        # position. Other objects on the next page do not consume it.
        from .gap_continuity import anchor as anchor_key,progress_for
        from . import continuous_text
        continuous=continuous_text.enabled(flow)
        limit=continuous_text.ATTEMPT_LIMIT if continuous else 2
        def stalled(target):
            feedback=staging.get('catalog_gap_pending_feedback') or {}
            details=feedback.get(target['gap_id']) or feedback.get(target.get('legacy_gap_id')) or target['kind']
            return FlowError('CATALOG_RECONCILE_UNRESOLVED',
                             f"{target['episode_id']} {target['scene_id']} 同一批已尝试{str(limit)+'次' if continuous else '两次'}仍未解决，已保留原回执。{details}",409)
        progress=progress_for(flow,pending.values())
        if retry_job is not None:
            selected=list(retry_job.get('batch_episode_ids') or [])
            gap_ids=[resolve_retry_id(pending,t) for t in retry_job['request']['payload']['gap_targets']]
            if len(gap_ids)>MAX_BATCH_GAPS and not retry_job['request'].get('catalog_gap_scene_policy'):
                gap_ids=select_gap_batch({k:v for k,v in pending.items() if k in gap_ids})
                selected=list(dict.fromkeys(pending[k]['episode_id'] for k in gap_ids))
            if not selected or not set(selected)<=set(ids):
                raise FlowError('CATALOG_RECONCILE_SCOPE','补缺范围已变化，原回执保留，请重新核对。',409)
        else:
            eligible=pending
            if ((continuous or self._graph_enabled(flow)) and not manual_restart
                    and not any(t.get('_active_page') for t in pending.values())):
                from collections import Counter
                counts=Counter(anchor_key(t) for t in pending.values())
                exhausted={}
                for target in pending.values():
                    key=anchor_key(target)
                    before=progress.get(key,{})
                    if before.get('attempts',0)>=limit and counts[key]>=before.get('count',0):
                        exhausted[target['episode_id'],target['scene_id']]=target
                eligible={gid:t for gid,t in pending.items() if (t['episode_id'],t['scene_id']) not in exhausted}
                if exhausted:
                    flow['catalog_gap_deferred_scenes']=[{'episode_id':eid,'scene_id':sid,'kind':t['kind']}
                         for (eid,sid),t in sorted(exhausted.items())]
                else:
                    flow.pop('catalog_gap_deferred_scenes',None)
                if not eligible:
                    raise stalled(next(iter(exhausted.values())))
            if continuous and not manual_restart and not any(t.get('_active_page') for t in pending.values()):
                single=next((t for t in eligible.values() if
                             progress.get(anchor_key(t),{}).get('attempts',0)>=continuous_text.SWITCH_AFTER),None)
                if single:
                    eligible={k:t for k,t in eligible.items() if
                              (t['episode_id'],t['scene_id'])==(single['episode_id'],single['scene_id'])}
            gap_ids=select_gap_batch(eligible)
            selected=list(dict.fromkeys(pending[gid]['episode_id'] for gid in gap_ids))
        try:pending=scoped_targets(pending,gap_ids)
        except ValueError as exc:raise FlowError('CATALOG_RECONCILE_SCOPE',str(exc),409) from exc
        gaps={}
        anchors={}
        for t in pending.values():
            # The retry budget follows stable source anchors, independent of model phrasing.
            key=anchor_key(t)
            row=gaps.setdefault(key,{'episode_id':t['episode_id'],'scene_id':t['scene_id'],'kind':t['kind'],'count':0})
            row['count']+=1
            anchors[key]=t
        current={}
        for key,row in gaps.items():
            previous=progress.get(key,{}) if not manual_restart else {}
            attempts=(previous['attempts']+1 if previous and row['count']>=previous['count'] else 1)
            if attempts>limit:
                raise stalled(anchors[key])
            current[key]={**row,'attempts':attempts}
        scope=hashlib.sha256(('|'.join(sorted(pending))).encode()).hexdigest()[:16]
        count=flow.get('retry_count',0)+1
        body={'kind':'plan_catalog','batch_episode_ids':selected,'catalog_gap_target_ids':gap_ids,'catalog_reconcile':True,'expected_version':p['version'],
            'request_id':'auto:'+flow['id']+':catalog-reconcile:'+scope+':'+str(count)}
        if retry_job is not None:body['catalog_gap_retry_of_job_id']=retry_job['id']
        prior=max((r['attempts'] for r in current.values()),default=1)-1
        if continuous and prior>=continuous_text.SWITCH_AFTER:
            body['_focus_gap_scene']=True
        submitted=self._start_job(p['id'],body)
        if continuous and prior>=continuous_text.SWITCH_AFTER and not any(
                r.get('stage')=='catalog_reconcile' and r.get('scene_id')==next(iter(current.values()))['scene_id']
                and r.get('episode_id')==selected[0] for r in flow.get('strategy_switches',())):
            flow.setdefault('strategy_switches',[]).append(dict(stage='catalog_reconcile',after=prior,
                episode_id=selected[0],scene_id=next(iter(current.values()))['scene_id'],
                strategy='scene_choices',job_id=submitted['job']['id']))
        flow.pop('batch_stopped_job_id',None)
        flow['catalog_gap_contract']=CONTRACT
        flow['catalog_gap_batch_policy']=BATCH_POLICY
        flow['catalog_gap_progress']={**progress,**current}
        if manual_restart and retry_job is not None:
            flow['catalog_gap_manual_single_retry_job_id']=submitted['job']['id']
        else:flow.pop('catalog_gap_manual_single_retry_job_id',None)
        flow.update(status='ACTIVE',stage='plan',plan_phase='catalog',job_id=submitted['job']['id'],job_ids=[],
            version=submitted['project']['version'],error=None,catalog_reconcile_active=True,
            catalog_reconcile_episode_ids=selected,retry_count=count)

    @staticmethod
    def _is_catalog_review(job):
        return job.get('kind')=='plan_catalog' and bool(
            job.get('catalog_review_only') or (job.get('request') or {}).get('catalog_review_only'))

    def _advance_catalog_review(self,flow,p,*,retry_source=None):
        """Queue wardrobe finalization only after the whole catalog is staged."""
        for key in ('catalog_review_progress','catalog_group_issues','catalog_group_error_code'):
            flow.pop(key,None)
        from .catalog_wardrobe import STAGED_WIRE_VERSION, pending
        from .catalog_wardrobe_retry import current_source, request_id
        staging=p.get('planning_staging') or {}
        frozen=staging.get('frozen') or {}
        ids=[e['id'] for e in p.get('episodes',[])]
        from .catalog_prop_review import ready as inventory_ready,request as inventory_request
        if not retry_source and inventory_ready(p,frozen) and set(ids)==set(frozen['source_versions']):
            from .flow_planning import planning_sources
            from .prepared_planning import stamp
            from .text_dispatch import _submit_budgeted
            from .input_budget import input_cost,input_budget,known_input
            sources=planning_sources(p)
            inventory=inventory_request(p,frozen,sources)
            if inventory:
                capacity=self.engine._input_capacity()
                if known_input(capacity) and input_cost(inventory,capacity)>input_budget(capacity):
                    flow.update(status='PAUSED',error='关键道具原文范围超过接口容量，未发送。')
                    return True
                body={'kind':'plan_catalog','expected_version':p['version'],'batch_episode_ids':ids,
                      'catalog_scope_only':True,'require_prop_inventory':True,
                      'request_id':'auto:'+flow['id']+':props-inventory:'+frozen['catalog_sha256'][:20]+':'+str(flow.get('retry_count',0))}
                flow['plan_phase']='catalog'
                _submit_budgeted(self,flow,p,body,sources,inventory,stamp(self.engine,p))
                return True
        if staging.get('batches') or not pending(frozen,ids,lambda:self.engine.catalog_review_sources(p)):
            return False
        action=frozen['catalog_sha256'][:24]
        round_no=flow.get('wardrobe_retry',0) if flow.get('wardrobe_catalog_sha')==action else 0
        if retry_source:
            if not current_source(flow,p,retry_source,ids):
                return False
            round_no=1
        body={'kind':'plan_catalog','expected_version':p['version'],'batch_episode_ids':ids,
              'catalog_wardrobe_finalize':True,
              'request_id':request_id(flow,STAGED_WIRE_VERSION,action,round_no)}
        if retry_source:
            body['catalog_wardrobe_retry_of_job_id']=retry_source['id']
            self._submit(flow,body)
            if flow.get('job_id')!=retry_source['id']:
                flow['wardrobe_retry']=round_no
            return True
        flow.update(plan_phase='catalog',wardrobe_retry=round_no,wardrobe_catalog_sha=action)
        self._submit(flow,body)
        return True

    def reconcile_staged_catalog(self, flow_id, expected_version, retry_unknown_job_id=None, accept_duplicate_charge=False):
        """Ask the model to revisit staged unresolved identities, then rerun their relationship batch."""
        with self.store.lock:
            flow=self._flows().get(flow_id)
            if not flow:raise FlowError('NOT_FOUND','自动流程不存在。',404)
            p=self.store.project(flow['project_id']);self.store.expected(p,{'expected_version':expected_version})
            queue=self.engine.queue_state(p['id'])
            if not queue.get('scope_paused') or queue.get('running') or queue.get('queued') or flow.get('stage')!='plan' or flow.get('plan_phase')!='relationships':
                raise FlowError('CATALOG_RECONCILE_BUSY','请先暂停当前项目并等待在途任务结束。',409)
            affected=self._unresolved_reference_batches(p)
            if not affected:
                raise FlowError('CATALOG_RECONCILE_SCOPE','当前目录复核需要明确受影响的关系批次，未修改项目。',409)
            old=self.store.state.get('jobs',{}).get(flow.get('job_id')) or {}
            if old.get('status')=='UNKNOWN' and (retry_unknown_job_id!=old.get('id') or accept_duplicate_charge is not True):
                raise FlowError('AUTO_RETRY_CONFIRM_REQUIRED','在途请求结果未知，须先确认后续重发可能产生的费用。',409)
            self._submit_catalog_reconcile(flow,p,affected)
            if old.get('status')=='UNKNOWN':
                flow.setdefault('retry_authorizations',[]).append({'source_job_id':old['id'],'accepted_duplicate_charge':True,'created_at':time.time(),'project_version':p['version']})
                flow['retry_job_ids']=list(dict.fromkeys(flow.get('retry_job_ids',[])+[old['id']]))
            self.store.save();return self._view(flow)

    @staticmethod
    def _repair_budget(flow, eid):
        return flow.get('expansion_retry_limits', {}).get(eid, 2)

    @staticmethod
    def _budget_pause(flow):
        if flow.get('stage') != 'video_prompts' or flow.get('status') != 'PAUSED':
            return False
        error = flow.get('error') or ''
        return (error == '其余可运行集已处理，待补集可按需增加次数。'
                or error.endswith(' 视频提示词自动补缺已达两次，已保存结果可继续使用。'))

    def _deferred_expansions(self, flow, project):
        if flow.get('stage') != 'video_prompts':
            return {}
        waiting = dict(flow.get('expansion_deferred') or {})
        # r155 paused before saving the exhausted episode or its missing IDs.
        if not waiting and self._budget_pause(flow):
            eid = (flow.get('error') or '').split(' ',1)[0]
            if eid in (project or {}).get('storyboards', {}):
                from .storyboard_expansion import missing_segments
                missing = missing_segments(project, eid)
                if missing:
                    waiting[eid] = missing
        return waiting

    def grant_expansion_retries(self, flow_id, body):
        eid = body.get('episode_id')
        count = body.get('additional_attempts')
        expected = body.get('expected_limit')
        if (not isinstance(eid,str) or type(count) is not int or count < 1 or
                type(expected) is not int or expected < 2 or count + expected > 9007199254740991):
            raise FlowError('INVALID_RETRY_BUDGET','增加次数须为正整数。',422)
        pid = self._scoped_flow_project(flow_id)
        with self.store.project_write(pid):
            self._load_flow_jobs(flow_id,pid)
            flow = self._flows()[flow_id]
            project = self.store.project(pid)
            self.store.expected(project,body)
            if flow.get('stage') != 'video_prompts' or flow.get('status') not in ('PAUSED','ACTIVE'):
                raise FlowError('RETRY_STAGE_CHANGED','流程阶段已变化，请刷新状态。',409)
            if expected != self._repair_budget(flow,eid):
                raise FlowError('RETRY_LIMIT_CHANGED','本集补缺上限已变化，请刷新状态。',409)
            if eid not in self._deferred_expansions(flow,project):
                raise FlowError('EPISODE_NOT_DEFERRED','本集当前无需增加补缺次数。',409)
            if any(j.get('kind')=='video_prompts' and j.get('episode_id')==eid and
                   j.get('project_id')==pid and j.get('status') in ('QUEUED','RUNNING','UNKNOWN')
                   for j in self.store.state['jobs'].values()):
                raise FlowError('RETRY_JOB_PENDING','本集尚有任务在途或结果未决。',409)
            # Compare and update the displayed total under the same write lock.
            # A duplicate click cannot increase it twice, even across processes.
            from .storyboard_expansion import missing_segments
            self._reuse_expansion_receipts(flow,project,eid,missing_segments(project,eid))
            flow.setdefault('expansion_retry_limits',{})[eid] = expected + count
            flow.setdefault('expansion_deferred',{}).pop(eid,None)
            if self._budget_pause(flow):
                flow.update(status='ACTIVE',error=None,version=project['version'])
            self.store.save()
            return self._view(flow)

    def _reuse_expansion_receipts(self, flow, project, eid, missing, *, only_job=None):
        """Revalidate paid responses without changing archived results or approved prompts."""
        from . import storyboard_expansion as expansion
        remaining=set(missing)
        db=self.store.connection
        if not remaining:return []
        rows=((only_job,),) if only_job else db.execute("""SELECT j.id FROM jobs j JOIN job_search_projection s ON s.job_id=j.id
            WHERE j.project_id=? AND j.kind='video_prompts' AND j.status IN ('SUCCEEDED','FAILED','UNKNOWN')
            AND json_extract(s.public_document,'$.episode_id')=? ORDER BY j.rowid DESC""",(project['id'],eid))
        # Parse on a detached episode board. Checkpoint once, before publishing
        # accepted missing rows. No raw receipt or existing prompt is rewritten.
        board=project['storyboards'][eid]
        saved=dict(board.get('prompt_expansion') or {})
        working_board={**board,'prompt_expansion':saved}
        working={**project,'storyboards':{**project['storyboards'],eid:working_board}}
        for row in rows:
            if not remaining:
                break
            stored=db.execute('SELECT document FROM jobs WHERE id=?',(row[0],)).fetchone()
            if not stored:continue
            source=json.loads(stored[0])
            diagnostic=(source.get('artifacts') or {}).get('diagnostic') or {}
            interrupted = diagnostic.get('category') in {'incomplete_stream','output_truncated','connection_error'}
            if (source.get('project_id')!=project['id'] or source.get('episode_id')!=eid or source.get('kind')!='video_prompts'
                    or not (source.get('status') in ('SUCCEEDED','UNKNOWN') or
                            source.get('status')=='FAILED' and (source.get('stage')=='response_format' or interrupted))
                    or not (remaining.intersection(source.get('segment_ids',())) and source.get('raw') and source.get('input_snapshot') and source.get('expansion_input_sha256'))):
                continue
            req=source.get('request') or {}
            try:
                if req.get('response_contract')==expansion.TRANSLATED_RESPONSE_CONTRACT:
                    parsed=expansion.revalidate_expansion_receipt(working,source,[sid for sid in missing if sid in remaining])
                else:
                    from .response_json import decode_response
                    try:
                        obj, _ = decode_response(source['raw'])
                    except ValueError:
                        if not interrupted:raise
                        parsed=None
                    else:
                        parsed=expansion.parse(obj,eid,source['segment_ids'],source['input_snapshot'],
                            response_contract=req.get('response_contract'),request=req)
                        parsed['segments']={sid:v for sid,v in parsed['segments'].items() if sid in remaining}
                if not parsed and interrupted:
                    parsed=expansion.parse_incomplete_stream(source['raw'],eid,source['segment_ids'],
                        source['input_snapshot'],response_contract=req.get('response_contract'),request=req)
                    parsed['segments']={sid:v for sid,v in parsed['segments'].items() if sid in remaining}
                applied=expansion.apply(working,source,parsed) if parsed and parsed['segments'] else []
            except (KeyError,ValueError,TypeError):
                continue
            remaining.difference_update(applied)
        if len(remaining) != len(missing):
            self.store.checkpoint(project,'job_result:video_prompts')
            board['prompt_expansion']=saved
            flow['version']=project['version']
        return [sid for sid in missing if sid in remaining]

    def resume(self, flow_id, expected_version, retry_failed=False, retry_unknown_job_id=None, relationship_batch_size=None, costume_continuity=None, stop_after_plan=False):
        if hasattr(self.store,'project_write') and not getattr(getattr(self.store.lock,'local',None),'depth',0):
            pid=self._scoped_flow_project(flow_id)
            with self.store.project_write(pid):
                self._load_flow_jobs(flow_id,pid)
                return self.resume(flow_id,expected_version,retry_failed,retry_unknown_job_id,relationship_batch_size,costume_continuity,stop_after_plan)
        with self.store.lock:
            flow = self._flows().get(flow_id)
            if not flow: raise FlowError('NOT_FOUND', '自动流程不存在。', 404)
            p = self.store.project(flow['project_id'])
            self.store.expected(p, {'expected_version': expected_version})
            if flow['status'] != 'PAUSED':
                # A manual maintenance pause controls admissions without
                # changing the main flow status. Let the explicit retry
                # reset failed storyboard chains only after that queue drains.
                queue=self.engine.queue_state(p['id'])
                active=self.store.connection.execute(
                    "SELECT 1 FROM jobs WHERE project_id=? AND status IN ('QUEUED','RUNNING') LIMIT 1",
                    (p['id'],)).fetchone() if getattr(self.store.lock.local,'project_scope',None)==p['id'] else None
                if not (flow['status']=='ACTIVE' and flow.get('stage')=='storyboard'
                        and retry_failed is True and queue.get('scope_paused')
                        and not queue.get('queued') and not queue.get('running') and not active):
                    raise FlowError('AUTO_NOT_PAUSED', '流程未暂停；请先安全暂停本项目并等待正在执行的任务结束。', 409)
            if type(stop_after_plan) is not bool or (stop_after_plan and flow['stage']!='plan'):
                raise FlowError('AUTO_STOP_SCOPE','仅在资产和场次规划阶段可指定完成后暂停。',422)
            from .text_provider_state import resume_account
            if (retry_unknown_job_id is None and relationship_batch_size is None and costume_continuity is None
                    and resume_account(self,flow,p,_flow_job_ids(flow))):
                if stop_after_plan:flow['stop_after_plan']=True
                self.store.save()
                return copy.deepcopy(flow)
            if flow.get('account_hold') and flow.get('run_policy'):
                raise FlowError('ACCOUNT_HOLD','请先恢复文本接口，再继续原流程。',409)
            flow.pop('account_hold',None)
            restart_pending=flow.get('batch_stopped_job_id') and (
                flow['stage'] in ('storyboard','video_prompts') or retry_unknown_job_id is not None)
            if (retry_failed is True or restart_pending) and relationship_batch_size is None and costume_continuity is None:
                from .text_atomic import restart as restart_batch
                if restart_batch(self,flow,p,retry_unknown_job_id,retry_failed=retry_failed):
                    # A requested endpoint must not bypass whole-batch restart.
                    if stop_after_plan:flow['stop_after_plan']=True
                    self.store.save()
                    return copy.deepcopy(flow)
            if self._graph_prompt_stage(flow) and relationship_batch_size is None and costume_continuity is None:
                from .prompt_graph_resume import resume as resume_graph
                return resume_graph(self, flow, p, retry_failed=retry_failed,
                                    retry_unknown_job_id=retry_unknown_job_id)
            if stop_after_plan:flow['stop_after_plan']=True
            if costume_continuity is not None:
                from .catalog_costume_continuity import valid_spec
                from .catalog_gap_closure import targets
                from . import native
                if (not valid_spec(costume_continuity) or flow.get('stage')!='plan'
                        or flow.get('plan_phase') not in ('catalog','relationships')
                        or relationship_batch_size is not None or retry_unknown_job_id is not None or retry_failed):
                    raise FlowError('CATALOG_COSTUME_CONTINUITY','当前流程不能单独恢复已批准的服装接续。',409)
                staging=p.get('planning_staging') or {}
                candidates=targets(staging,[x['id'] for x in p['episodes']],remaining=True)
                approved=next((t for k,t in candidates.items() if costume_continuity['gap_id'] in (k,t['legacy_gap_id'])),None)
                if approved:costume_continuity={**costume_continuity,'gap_id':approved['gap_id']}
                previous=self.store.state['jobs'].get(flow.get('job_id')) or {}
                if (not approved or approved['kind']!='MISSING_LOOK' or
                        costume_continuity['person_ref'] not in approved['visible_without_look'] or
                        (previous and previous.get('status') not in ('FAILED','SUCCEEDED','CANCELLED'))):
                    raise FlowError('CATALOG_COSTUME_CONTINUITY','接续缺项或旧回执已变化。',409)
                action=native.digest(costume_continuity)[:24]
                if action in (flow.get('approved_costume_requests') or {}):
                    raise FlowError('CATALOG_COSTUME_ALREADY_SENT','相同的已批准接续请求已经提交，不重复发送。',409)
                eid=approved['episode_id']
                result=self._start_job(p['id'],{'kind':'plan_catalog','batch_episode_ids':[eid],'catalog_reconcile':True,
                    'catalog_costume_continuity':costume_continuity,'expected_version':p['version'],
                    'request_id':'auto:'+flow['id']+':costume-continuity:'+action})
                jid=result['job']['id']
                flow.setdefault('approved_costume_requests',{})[action]=jid
                flow['bounded_costume_target']={'episode_id':eid,'scene_id':approved['scene_id']}
                flow.update(status='ACTIVE',plan_phase='catalog',version=result['project']['version'],job_id=jid,error=None,
                            catalog_reconcile_active=True,catalog_reconcile_episode_ids=[eid],job_ids=[])
                self.store.save()
                return copy.deepcopy(flow)
            if self._budget_pause(flow) and not retry_failed and retry_unknown_job_id is None and relationship_batch_size is None:
                # Continue other episodes while preserving any in-flight or unresolved job IDs.
                flow.update(status='ACTIVE',error=None,version=p['version'])
                self.store.save()
                return copy.deepcopy(flow)
            from .transient_retry import (
                _recover_retained, record_relationship_split, relationship_interruption,
                relationship_retry_scope, retain_relationship_scope, temporary_service_error,
            )
            old = self.store.state.get('jobs', {}).get(flow.get('job_id')) or {}
            from .catalog_wardrobe_recovery import paused_failure
            if relationship_batch_size is None and retry_unknown_job_id is None and paused_failure(flow,old):
                if self._recover_wardrobe_final(flow,p,old):
                    self.store.save()
                    return copy.deepcopy(flow)
                if retry_failed is not True:
                    raise FlowError('AUTO_RETRY_CONFIRM_REQUIRED',
                        '全剧服装原回执未通过现行核验，已保留。请核对后再明确选择重发。',409)
                flow.update(status='ACTIVE',version=p['version'],error=None,job_id=None,
                            retry_count=flow.get('retry_count',0)+1,
                            retry_job_ids=list(dict.fromkeys(flow.get('retry_job_ids',[])+[old['id']])))
                self.store.save()
                return copy.deepcopy(flow)
            # A complete failed receipt may now satisfy the current rules. Reuse
            # it before a paid retry, only for the same unchanged, unfilled batch.
            staging=p.get('planning_staging') or {}
            if (relationship_batch_size is None and retry_unknown_job_id is None
                    and self._failed_whole_catalog_batch(flow,old)
                    and not staging.get('catalog_continuation')):
                if self._recover_catalog_batch(flow,p,old):
                    self.store.save()
                    return copy.deepcopy(flow)
                if retry_failed is True:
                    self._rerun_whole_catalog_batch(flow,p,old)
                    self.store.save()
                    return copy.deepcopy(flow)
            if (retry_failed is True and relationship_batch_size is None and retry_unknown_job_id is None
                    and self._continue_truncated_relationship(flow, p, old)):
                self.store.save()
                return copy.deepcopy(flow)
            if (retry_failed is True and relationship_batch_size is None and retry_unknown_job_id is None
                    and flow.get('stage')=='plan' and (old.get('request') or {}).get('catalog_gap_contract')
                    and old.get('status')=='FAILED' and old.get('stage')=='response_format'):
                from .catalog_gap_closure import BATCH_POLICY
                is_current=flow.get('catalog_gap_batch_policy')==BATCH_POLICY
                self._submit_catalog_reconcile(flow,p,self._unresolved_reference_batches(p),
                    retry_job=old if is_current else None,manual_restart=True)
                self.store.save()
                return copy.deepcopy(flow)
            from .catalog_continuation import can_reuse, eligible, reduced_batch_limit
            if (relationship_batch_size is None and retry_unknown_job_id is None
                    and flow.get('stage')=='plan' and flow.get('plan_phase')=='catalog'
                    and not flow.get('job_ids') and can_reuse(flow,old)
                    and flow.get('catalog_prefix_recoveries',0)<2 and eligible(old)
                    and self.engine.recover_catalog_prefix(p,old)):
                flow.update(status='ACTIVE',job_id=None,version=p['version'],error=None,
                            catalog_prefix_recoveries=flow.get('catalog_prefix_recoveries',0)+1,
                            catalog_batch_size=reduced_batch_limit(old,flow.get('catalog_batch_size')))
                self.store.save()
                return copy.deepcopy(flow)
            from .verbatim_draft import LEGACY_DRAFT_JOBS
            if (flow.get('stage')=='draft' and old.get('kind') in LEGACY_DRAFT_JOBS
                    and old.get('status') in ('FAILED','UNKNOWN','NEEDS_USER_ACTION','CANCELLED')
                    and not flow.get('job_ids')):
                flow.update(status='ACTIVE',job_id=None,force_draft_regeneration=True,
                            version=p['version'],error=None)
                self.store.save()
                return copy.deepcopy(flow)
            from .catalog_reference_repair import is_reference_failure
            from .catalog_visual_marker import is_failure as is_marker_failure
            if relationship_batch_size is None and retry_unknown_job_id is None and flow.get('stage')=='plan':
                request=old.get('request') or {}
                if ((request.get('catalog_reference_repair') or
                     (request.get('catalog_visual_marker_repair') and not old.get('marker_repaired_wire')))
                        and old.get('status')=='FAILED'):
                    raise FlowError('CATALOG_REPAIR_NOT_APPLIED',old.get('error') or '定向补修未通过，原回执和暂存目录已保留。',409)
                if self._is_catalog_format_failure(flow,old) and (is_reference_failure(old) or is_marker_failure(old)):
                    if is_marker_failure(old) and old.get('raw'):
                        try:
                            self.engine.reassemble_plan(p['id'],{'expected_version':p['version'],'source_job_id':old['id'],'_compact_result':True})
                        except FlowError:
                            pass
                        else:
                            flow.update(status='ACTIVE',version=p['version'],error=None)
                            self.store.save()
                            return copy.deepcopy(flow)
                    retry_failed=True
            pending=_pending_single_receipt(flow,old)
            catalog_resume=self._catalog_can_resume(flow,old)
            if (relationship_batch_size is None and (pending or catalog_resume)
                    and (retry_unknown_job_id is None or (pending and retry_unknown_job_id==old['id']))):
                if catalog_resume:
                    draft=p.get('draft') or {}
                    if not draft.get('confirmed') or draft.get('source_stale'):
                        raise FlowError('INPUT_CHANGED','制作稿已变更，请确认当前制作稿后继续资产规划。',409)
                if pending and old.get('kind')=='plan_rel_batch' and not self.engine._reassembly_matches(old):
                    raise FlowError('INPUT_CHANGED','原稿或冻结资产已变更，当前场次关系请求无法接续。',409)
                if _recover_retained(self,flow,p,old):
                    flow.update(status='ACTIVE',version=p['version'],error=None)
                    self.store.save()
                    return copy.deepcopy(flow)
                if old['status']=='UNKNOWN':
                    if retry_unknown_job_id is None:
                        raise FlowError('AUTO_JOB_UNRESOLVED','原回执无法完整恢复，原请求可能已计费。请核对后再确认是否重发该任务。',409)
                else:
                    retry_failed=True
            diagnostic = (old.get('artifacts') or {}).get('diagnostic') or {}
            if (relationship_batch_size is None and retry_failed is True and old.get('status') == 'FAILED'
                    and not old.get('service_retry_exhausted') and temporary_service_error(diagnostic)):
                flow.update(status='ACTIVE', error=None)
                self.store.save()
                return copy.deepcopy(flow)
            if relationship_batch_size is not None:
                old=self.store.state.get('jobs',{}).get(flow.get('job_id')) or {}
                if not flow.get('fresh_plan_no_failed_reuse') or flow.get('stage')!='plan' or flow.get('plan_phase')!='relationships' or old.get('kind')!='plan_rel_batch' or old.get('status')!='FAILED' or retry_failed is not True:
                    raise FlowError('PLAN_BATCH_CHANGE_INVALID','只能为当前完整重跑中的失败关系批次调整大小。',409)
                if type(relationship_batch_size) is not int or not 1<=relationship_batch_size<=100:
                    raise FlowError('PLAN_BATCH_SIZE_INVALID','关系批次大小无效。',422)
                flow['relationship_batch_size']=relationship_batch_size
            ids = _flow_job_ids(flow)
            if flow.get('stage') in ('storyboard','video_prompts'):
                ids=[jid for jid in ids if not self._episode_job_complete_or_progressed(p,self.store.state['jobs'].get(jid))]
                flow.update(job_id=None,job_ids=ids)
            if ids:
                jobs = [self.store.state['jobs'].get(jid) for jid in ids]
                failed_empty=set()
                if flow['stage'] == 'storyboard' and retry_failed is True and retry_unknown_job_id is None:
                    # A failed initial response with no usable plan can be sent
                    # again. Never reopen an unresolved charge or a retained repair.
                    empty_jobs = [
                        item for item in jobs if item and not item.get('auto_repair_of_job_id')
                        and (storyboard_empty_truncation(item) or storyboard_schema_rejected(item)
                             or storyboard_empty_service_failure(item))
                    ]
                    parent_ids={item['service_retry_of_job_id'] for item in empty_jobs if item.get('service_retry_of_job_id')}
                    if parent_ids and hasattr(self.store,'load_scoped_jobs'):
                        self.store.load_scoped_jobs(project_id=p['id'],ids=parent_ids)
                    # A failed transport retry does not settle its original
                    # request. Keep the failed successor as the episode's stop.
                    def can_reopen(item):
                        parent_id=item.get('service_retry_of_job_id')
                        if not parent_id:
                            return True
                        parent=self.store.state['jobs'].get(parent_id)
                        return bool(parent and parent.get('project_id')==p['id']
                                    and parent.get('episode_id')==item.get('episode_id')
                                    and parent.get('status')=='FAILED'
                                    and (not storyboard_empty_service_failure(item)
                                         or (not parent.get('auto_repair_of_job_id') and not (parent.get('raw') or '').strip())))
                    failed_empty={item['id'] for item in empty_jobs if can_reopen(item)}
                    if failed_empty:
                        sources=flow.get('auto_storyboard_sources',{})
                        for item in empty_jobs:
                            eid=item.get('episode_id')
                            if item['id'] in failed_empty and sources.get(eid) in (item['id'],item.get('service_retry_of_job_id')):
                                # A terminal blank initial reply cannot supply a
                                # segment to patch. Reopen only its own episode.
                                sources.pop(eid,None)
                        flow['retry_job_ids'] = list(dict.fromkeys([
                            *flow.get('retry_job_ids', []), *(jid for jid in ids if jid in failed_empty),
                        ]))
                        ids=[jid for jid in ids if jid not in failed_empty]
                        jobs=[j for j in jobs if not j or j['id'] not in failed_empty]
                        flow.update(version=p['version'], job_id=None,job_ids=ids,
                                    retry_count=flow.get('retry_count', 0)+1)
                        flow.pop('storyboard_input_sha256', None)
                        flow.pop('storyboard_interface_block', None)
                        if not ids:
                            flow.update(status='ACTIVE',error=None)
                            self.store.save()
                            return copy.deepcopy(flow)
                acknowledged = [j for j in jobs if j and j['id']==retry_unknown_job_id and j['status']=='UNKNOWN'
                                and j.get('project_id')==p['id'] and not j.get('published')
                                and (j['kind'] in ('storyboard','video_prompts')
                                     or _pending_single_receipt(flow,j))]
                if retry_unknown_job_id and len(acknowledged)!=1:
                    raise FlowError('AUTO_RETRY_TARGET_CHANGED', '待重发的文本任务已变化，请刷新后确认。',409)
                # A two-episode batch can contain two unknown upstream results.
                # Each ID still requires its own explicit charge acknowledgement.
                if flow.get('stage') in ('storyboard','video_prompts'):
                    approved=set(flow.get('unknown_retry_approved_ids',[])) & set(ids)
                    approved.update(j['id'] for j in acknowledged)
                    unknown=[j for j in jobs if j and j['status']=='UNKNOWN']
                    pending=[j for j in unknown if j['id'] not in approved]
                    failed_here=[j for j in jobs if self._retryable_job(j)]
                    failed_approved=set(flow.get('failed_retry_approved_ids',[])) & set(ids)
                    if retry_failed is True:failed_approved.update(j['id'] for j in failed_here)
                    pending_failed=[j for j in failed_here if j['id'] not in failed_approved]
                    if failed_empty and pending:
                        # Reopen confirmed terminal blank episodes while keeping
                        # unresolved requests reserved for individual confirmation.
                        flow.update(status='ACTIVE',error=None)
                        self.store.save()
                        return copy.deepcopy(flow)
                    if (pending or pending_failed) and (retry_unknown_job_id or retry_failed is True):
                        flow['unknown_retry_approved_ids']=sorted(approved)
                        flow['failed_retry_approved_ids']=sorted(failed_approved)
                        flow['error']=_RETRY_REMAINDER
                        self.store.save();return copy.deepcopy(flow)
                    acknowledged=[j for j in unknown if j['id'] in approved]
                if any(not j or (j not in acknowledged and not self._retryable_job(j) and (j['status'] != 'SUCCEEDED' or not j.get('published'))) for j in jobs):
                    raise FlowError('AUTO_JOB_UNRESOLVED', '原任务状态尚未确认，暂不能恢复流程。请在任务后台查看详情。', 409)
                failed = [j for j in jobs if self._retryable_job(j)]
                if failed or acknowledged:
                    if failed and retry_failed is not True and not (flow.get('stage') in ('storyboard','video_prompts') and all(j['id'] in failed_approved for j in failed)):
                        raise FlowError('AUTO_RETRY_CONFIRM_REQUIRED', '原任务失败；请先恢复已有结果，或明确选择重新生成失败任务。', 409)
                    if retry_failed is True and len(failed)==1 and failed[0].get('kind')=='dialogue_repair':
                        self._recover_dialogue_scope_history(flow,p,failed[0])
                    if len(ids)==1 and self._is_catalog_review((failed+acknowledged)[0]):
                        source=(failed+acknowledged)[0]
                        if not self.engine._reassembly_matches(source):
                            raise FlowError('INPUT_CHANGED','资产疑点复核的目录或原稿已变化，请先核对现有结果。',409)
                        progress=flow.get('catalog_review_progress') or {}
                        if progress.get('rounds'):
                            progress['retry_scope']=progress['rounds'][-1]['fingerprint']
                    manual_catalog_source=None
                    if (retry_failed is True and len(ids)==1 and len(failed)==1
                            and self._is_catalog_format_failure(flow,failed[0])):
                        if not self._catalog_repair_source_matches(flow,failed[0]):
                            raise FlowError('REPAIR_SOURCE_INVALID','原目录回执不完整或规划输入已变化，无法定向补缺。',409)
                        manual_catalog_source=failed[0]['id']
                    if flow.get('stage')=='video_prompts':
                        for item in failed+acknowledged:flow.setdefault('auto_expansion_repairs',{}).pop(item.get('episode_id'),None)
                    if flow.get('stage')=='storyboard':
                        # Continue from the retained receipt. Clearing these IDs
                        # made a format failure look like a new first-pass episode.
                        for item in failed+acknowledged:
                            eid=item.get('episode_id')
                            flow.setdefault('auto_storyboard_repairs',{}).pop(eid,None)
                            flow.setdefault('auto_storyboard_repair_totals',{}).pop(eid,None)
                            flow.setdefault('auto_storyboard_repair_new_chains',[]).append(eid)
                            if (item['status']=='FAILED' and item.get('stage')=='response_format'
                                    and item.get('raw')):
                                flow.setdefault('auto_storyboard_reopened_sources',{})[eid]=item['id']
                        ids=reset_unsent_storyboard_jobs(flow,ids,failed)
                        ids=_release_confirmed_empty_boards(flow,ids,acknowledged)
                        flow.update(status='ACTIVE',version=p['version'],error=None,job_id=None,job_ids=ids)
                        flow.pop('unknown_retry_approved_ids',None)
                        flow.pop('failed_retry_approved_ids',None)
                        for accepted in acknowledged:
                            flow.setdefault('retry_authorizations',[]).append({'source_job_id':accepted['id'],
                                'accepted_duplicate_charge':True,'created_at':time.time(),'project_version':p['version']})
                        self.store.save()
                        return copy.deepcopy(flow)
                    if flow.get('stage')=='asset_prompts':flow.pop('auto_prompt_recoveries',None)
                    flow['retry_count'] = flow.get('retry_count', 0) + 1
                    flow['retry_job_ids'] = list(dict.fromkeys(flow.get('retry_job_ids', []) + [j['id'] for j in failed+acknowledged]))
                    for accepted in acknowledged:
                        flow.setdefault('retry_authorizations',[]).append({'source_job_id':accepted['id'],
                            'accepted_duplicate_charge':True,'created_at':time.time(),'project_version':p['version']})
                        diagnostic = (accepted.get('artifacts') or {}).get('diagnostic') or {}
                        scope = relationship_retry_scope(flow, accepted, diagnostic)
                        if scope:
                            record_relationship_split(flow, accepted, scope)
                        elif relationship_interruption(flow, accepted, diagnostic):
                            retain_relationship_scope(flow, accepted, len(accepted['batch_episode_ids']))
                    flow.pop('unknown_retry_approved_ids',None)
                    flow.pop('failed_retry_approved_ids',None)
                    flow['retry_asset_ids'] = [j['asset_id'] for j in failed if j.get('asset_id')]
                    if manual_catalog_source:
                        flow['manual_catalog_repair_source_id']=manual_catalog_source
                    else:
                        flow.pop('manual_catalog_repair_source_id',None)
                    flow['job_id'] = manual_catalog_source
                    flow['job_ids'] = []
                    flow['accepted_results'] = 0
            if p.get('draft',{}).get('source_stale'):
                flow.update(stage='draft',index=0,batch=0,job_id=None,job_ids=[],accepted_results=0)
                flow.pop('plan_phase',None)
            elif flow.get('stage') == 'storyboard' and not ids:
                prompts=assets.prompt_rows(p)
                if any(row['available'] and row['status']!='current' for row in prompts.values()):
                    flow.update(stage='asset_prompts',index=0,batch=0,job_id=None,job_ids=[],accepted_results=0)
                    flow.pop('storyboard_input_sha256',None)
            elif flow.get('stage') in ('video_prompts','images','video','export') and not _flow_job_ids(flow):
                if text_completion.handoff(p, self.engine, flow):
                    self.store.save()
                    return copy.deepcopy(flow)
            flow.update(status='ACTIVE', version=p['version'], error=None)
            if flow.get('stage')=='storyboard':flow.pop('storyboard_input_sha256',None)
            self.store.save()
            return copy.deepcopy(flow)

    @staticmethod
    def _is_catalog_format_failure(flow,job):
        from .catalog_reference_repair import is_reference_failure
        from .catalog_task_contract import repair_allowed
        from .catalog_continuation import can_reuse
        from .catalog_visual_marker import is_failure as is_marker_failure
        from .catalog_repair import missing_look_number_collision
        scoped_failure=is_reference_failure(job) or is_marker_failure(job) or missing_look_number_collision(job)
        return (flow.get('stage')=='plan'
                and job.get('kind')=='plan_catalog' and job.get('status')=='FAILED'
                and job.get('stage')=='response_format' and not AutoWorkflow._is_catalog_review(job)
                and not (job.get('request') or {}).get('catalog_reference_repair')
                and (not (job.get('request') or {}).get('catalog_visual_marker_repair') or
                     (is_reference_failure(job) and bool(job.get('marker_repaired_wire'))))
                and (scoped_failure or (can_reuse(flow,job) and repair_allowed(job))))

    def _catalog_repair_source_matches(self,flow,job):
        return self._is_catalog_format_failure(flow,job) and job.get('raw') and self.engine._reassembly_matches(job)

    def advance(self, flow_id):
        if hasattr(self.store,'project_write') and not getattr(getattr(self.store.lock,'local',None),'depth',0):
            pid=self._scoped_flow_project(flow_id)
            with self.store.project_write(pid):
                self._load_flow_jobs(flow_id,pid)
                return self.advance(flow_id)
        with self.store.lock:
            flow = self._flows().get(flow_id)
            if not flow:
                raise FlowError('NOT_FOUND', '自动流程不存在。', 404)
            if flow['status'] not in ('ACTIVE', 'REVIEW'):
                return copy.deepcopy(flow)
            if flow.get('manual_plan_request_id') and flow['stage'] == 'asset_prompts':
                flow.update(status='COMPLETED', stage='done', error=None)
                self.store.save()
                return copy.deepcopy(flow)
            if flow.get('stop_after_plan') and flow['stage']=='asset_prompts':
                # This run was explicitly scoped to catalog and scene binding.
                # Do not enqueue the next paid prompt stage.
                flow.pop('stop_after_plan',None)
                flow.update(status='PAUSED',error=None)
                self.store.save()
                return copy.deepcopy(flow)
            if flow.get('stage')!='plan':
                flow.pop('fresh_plan_no_failed_reuse',None)
                flow.pop('relationship_batch_size',None)
                flow.pop('catalog_batch_size',None)
            p = self.store.project(flow['project_id'])
            if self.engine.provider.profile().get('mode') != flow.get('text_mode'):
                flow.update(status='PAUSED', error='文本执行模式已变化，请检查配置。')
                self.store.save()
                return copy.deepcopy(flow)
            if flow['stage'] in ('images', 'video', 'export'):
                text_completion.handoff(p, self.engine, flow)
                self.store.save()
                return copy.deepcopy(flow)
            ids=_flow_job_ids(flow)
            from .response_repair import provider_blocked
            from .text_provider_state import hold, account_failure, QUOTA
            rejected_accounts=[self.store.state['jobs'][jid] for jid in ids
                               if account_failure(self.store.state['jobs'].get(jid))]
            if rejected_accounts and hold(flow,p,max(rejected_accounts,key=lambda j:account_failure(j)==QUOTA)):
                self.store.save()
                return copy.deepcopy(flow)
            from .restricted_rewrite import episode_refusal
            for jid in ids:
                rejected=self.store.state['jobs'].get(jid) or {}
                if episode_refusal(flow,rejected):
                    continue
                if (flow.get('stage')=='storyboard' and _filtered_board(rejected)
                        and rejected.get('project_id')==p['id'] and rejected.get('episode_id') in {ep['id'] for ep in p.get('episodes',[])}):
                    continue
                if rejected.get('status') in ('FAILED','UNKNOWN','NEEDS_USER_ACTION') and provider_blocked(rejected):
                    flow.update(status='PAUSED',version=p['version'],error=rejected.get('error') or '接口限制、额度或权限异常，请核对原回执。')
                    self.store.save()
                    return copy.deepcopy(flow)
            local_fault=next((self.store.state['jobs'].get(jid) for jid in ids
                              if local_preparation_block(self.store.state['jobs'].get(jid))),None)
            if local_fault:
                typ=((local_fault.get('artifacts') or {}).get('diagnostic') or {}).get('exception_type') or '本地异常'
                episode=(local_fault.get('episode_id') or '')
                flow.update(status='PAUSED',version=p['version'],
                            error=f'{episode} 本地请求组装异常（{typ}），未发送API；为避免重复失败已暂停本项目文本流程。')
                self.store.save()
                return copy.deepcopy(flow)
            from . import text_atomic
            if flow.get('batch_policy') == text_atomic.POLICY:
                intercepted=text_atomic.advance(self,flow,p,ids)
                if intercepted:
                    if intercepted is not text_atomic.RETRY_PENDING:self.store.save()
                    return copy.deepcopy(flow)
            from .transient_retry import retry_flow_jobs
            from .catalog_continuation import can_reuse, eligible, reduced_batch_limit
            source=self.store.state['jobs'].get(flow.get('job_id')) or {}
            if (flow.get('stage')=='plan' and flow.get('plan_phase')=='catalog'
                    and can_reuse(flow,source) and flow.get('catalog_prefix_recoveries',0)<2
                    and eligible(source) and self.engine.recover_catalog_prefix(p,source)):
                deadlines=flow.get('service_retry_deadlines',{})
                deadlines.pop(source['id'],None)
                flow.update(job_id=None,version=p['version'],error=None,
                            catalog_prefix_recoveries=flow.get('catalog_prefix_recoveries',0)+1,
                            catalog_batch_size=reduced_batch_limit(source,flow.get('catalog_batch_size')))
                self.store.save()
                return copy.deepcopy(flow)
            if flow.get('batch_policy')==text_atomic.POLICY and flow['stage'] in ('storyboard','video_prompts'):
                # A production draft has one owner for both episode stages.
                from . import continuous_text
                if continuous_text.enabled(flow):
                    from .episode_pipeline import advance as dispatch_episodes
                    return dispatch_episodes(self,flow,p,ids)
                if flow['stage']=='storyboard':return self._storyboard_advance(flow,p)
                return self._video_prompts_advance(flow,p)
            waiting_retry = retry_flow_jobs(self, flow, p)
            if flow['status'] == 'PAUSED':
                return copy.deepcopy(flow)
            if waiting_retry and flow['stage'] not in ('storyboard','video_prompts'):
                return copy.deepcopy(flow)
            if flow['stage']=='storyboard':
                return self._storyboard_advance(flow,p)
            if flow['stage']=='video_prompts':
                return self._video_prompts_advance(flow,p)
            if flow['job_id']:
                job = self.store.state['jobs'].get(flow['job_id'])
                if not job:
                    flow.update(status='PAUSED', error='任务记录不存在。')
                elif job['status'] in ('QUEUED', 'RUNNING'):
                    return copy.deepcopy(flow)
                elif job['status'] != 'SUCCEEDED' or not job.get('published'):
                    from .text_job_recovery import recover
                    recover(self,flow,p,job)
                else:
                    from .text_dispatch import published
                    published(self,flow,p,job)
                self.store.save()
                return copy.deepcopy(flow)
            if p['version'] != flow['version']:
                if (flow['stage']=='asset_prompts' and flow.get('asset_prompt_plan_sha256')
                        and flow['asset_prompt_plan_sha256']==assets.prompt_flow_fingerprint(p)):
                    flow['version']=p['version']
                else:
                    flow.update(status='PAUSED', error='项目已被修改，请检查后处理。')
                    self.store.save()
                    return copy.deepcopy(flow)
            from .text_dispatch import schedule
            schedule(self,flow,p)
            self.store.save()
            return copy.deepcopy(flow)

    @staticmethod
    def _storyboard_job_applied(project,job):
        if not job:return False
        board=project.get('storyboards',{}).get(job.get('episode_id'))
        if text_completion.needs_board(project,job.get('episode_id')):return False
        from .native import digest
        previous=job.get('storyboard_target_sha256') or digest(job.get('input_snapshot',{}).get('storyboards',{}).get(job.get('episode_id')))
        return bool((job.get('status')=='SUCCEEDED' and job.get('published')) or
                    board.get('source_job_id')==job['id'] or board.get('summary',{}).get('job_id')==job['id'] or
                    digest(board)!=previous)

    def _storyboard_advance(self,flow,p):
        """Recover complete retained replies and isolate failed episodes."""
        ids=_flow_job_ids(flow)
        jobs=[self.store.state['jobs'].get(jid) for jid in ids]
        fingerprint=self.engine.storyboard_input_fingerprint(p)
        frozen=flow.get('storyboard_input_sha256')
        if not frozen and jobs and jobs[0]:
            first=jobs[0]; frozen=first.get('storyboard_input_sha256') or self.engine.storyboard_input_fingerprint(first.get('input_snapshot',{}))
        if (frozen and frozen!=fingerprint) or (not frozen and not ids and flow['version']!=p['version']):
            flow.update(status='PAUSED',error='分镜输入已变化，已有结果保留；请核对修改后继续。')
            self.store.save();return copy.deepcopy(flow)
        from .text_atomic import independent_stop, stop_notice
        isolated={}
        active=[];waiting=[];blocked=[];progressed=False;retry_candidates=set()
        cast_blocks={}
        input_blocks={}
        repair_sources=flow.setdefault('auto_storyboard_sources',{})
        repair_attempts=flow.setdefault('auto_storyboard_repairs',{})
        totals=flow.setdefault('auto_storyboard_repair_totals',{})
        consumed=flow.setdefault('auto_storyboard_improvements_consumed',[])
        new_chains=flow.setdefault('auto_storyboard_repair_new_chains',[])
        reopened=flow.setdefault('auto_storyboard_reopened_sources',{})
        old_unscoped=flow.get('auto_storyboard_full_retries') or {}
        restricted_attempts=flow.setdefault('auto_restricted_rewrites',{})
        replaced=flow.setdefault('replaced_unsent_storyboard_repairs',{})
        tail_pending=flow.setdefault('storyboard_tail_repair_pending',{})
        tail_done=flow.setdefault('storyboard_tail_repair_attempted',{})
        for jid,job in zip(ids,jobs):
            if not job:blocked.append(jid);continue
            if jid in flow.get('service_retry_deadlines', {}): waiting.append(jid);continue
            if job.get('status') in ('QUEUED','RUNNING'):active.append(jid);continue
            if job.get('kind')=='restricted_rewrite':
                if job.get('status')=='SUCCEEDED' and job.get('published') and job.get('restriction_source_job_id'):
                    eid=job['episode_id']
                    repair_sources[eid]=job['restriction_source_job_id']
                    retry_candidates.add(eid)
                    progressed=True;continue
                blocked.append(jid);continue
            if job.get('storyboard_after_translation'):
                if job['status']=='SUCCEEDED' and job.get('published'):
                    if not job.get('storyboard_successor_job_id'):
                        eid=job['episode_id']
                        source=job['storyboard_after_translation'].get('auto_repair_of_job_id')
                        if source:repair_sources[eid]=source
                        retry_candidates.add(eid)
                    progressed=True
                else:
                    blocked.append(jid)
                continue
            if self._storyboard_job_applied(p,job):
                reopened.pop(job.get('episode_id'),None)
                progressed=True;continue
            eid=job.get('episode_id')
            if independent_stop(flow,job):
                blocked.append(jid)
                isolated[eid]=jid
                continue
            if _filtered_board(job):
                blocked.append(jid)
                cast_blocks[jid]=_filtered_board_notice(eid)
                continue
            explicitly_reopened=reopened.get(eid)==jid
            if eid not in totals:
                # Existing flows may already have reset the consecutive counter.
                # Count retained automatic patch jobs as well as that counter.
                prefix='auto:'+flow['id']+':'
                if getattr(getattr(getattr(self.store,'lock',None),'local',None),'depth',0):
                    # Only the matching flow and episode need the original
                    # request. CASE keeps the large snapshot off the other rows.
                    historical=self.store.connection.execute("""SELECT count(*) FROM jobs j
                        LEFT JOIN job_search_projection s ON s.job_id=j.id
                        WHERE j.project_id=? AND j.kind='storyboard'
                        AND CASE WHEN coalesce(json_extract(nullif(s.document,''),'$.episode_id'),json_extract(j.document,'$.episode_id'))=?
                            AND substr(coalesce(json_extract(nullif(s.document,''),'$.request_id'),json_extract(j.document,'$.request_id')),1,?)=?
                            THEN json_extract(j.document,'$.request.patch_contract') END IS NOT NULL""",
                        (p['id'],eid,len(prefix),prefix)).fetchone()[0]
                else:
                    historical=sum(1 for old in self.store.state['jobs'].values()
                        if old.get('project_id')==p['id'] and old.get('episode_id')==eid
                        and (old.get('request') or {}).get('patch_contract')
                        and str(old.get('request_id','')).startswith(prefix))
                totals[eid]=0 if eid in new_chains else max(repair_attempts.get(eid,0),historical)
                if eid in new_chains:new_chains.remove(eid)
            diagnostic=(job.get('artifacts') or {}).get('diagnostic') or {}
            request=job.get('request') or {}
            if (job['status']=='FAILED' and diagnostic.get('category')=='legacy_storyboard_repair_unsent'
                    and not job.get('physical_dispatch_count') and self.engine._storyboard_publishable(p,job)):
                source=job.get('auto_repair_of_job_id')
                if source:
                    replaced[eid]=jid
                    repair_sources[eid]=source
                    retry_candidates.add(eid)
                    progressed=True
                    repair_attempts[eid]=max(0,repair_attempts.get(eid,0)-1)
                    totals[eid]=max(0,totals[eid]-1)
                    continue
            if (jid not in consumed and job.get('status')=='FAILED' and job.get('repair_candidate_raw')
                    and request.get('patch_contract')=='R52_STORYBOARD_RANGE_REPAIR_V1'
                    and not request.get('tail_dialogue_repair')):
                try:
                    from .response_json import decode_response
                    from .storyboard_repair import timing_error_indices,dialogue_issues
                    before=request['candidate_before_patch'];after=decode_response(job['repair_candidate_raw'])[0]
                    turns=request['original_request']['payload'].get('required_dialogue',[])
                    from .storyboard_cut_points import ORDERED_SPEECH
                    ordered_speech=request.get(ORDERED_SPEECH,False)
                    count=lambda v:len(timing_error_indices(v,ordered_speech=ordered_speech))+len(dialogue_issues(v,turns))
                    if count(after)<count(before):
                        repair_attempts[eid]=0
                        consumed.append(jid)
                except (ValueError,KeyError,TypeError):pass
            empty_output = storyboard_empty_truncation(job)
            schema_error = storyboard_schema_rejected(job)
            if empty_output or schema_error:
                blocked.append(jid)
                continue
            if job.get('status') in ('FAILED','UNKNOWN') and self._recover_storyboard_chain(p, flow, job):
                progressed=True;continue
            from .response_repair import MAX_RESPONSE_REPAIRS, POLICY
            if (job.get('status') == 'FAILED' and job.get('stage') == 'response_format'
                    and job.get('response_repair_policy') == POLICY and job.get('response_repair_exhausted')
                    and not explicitly_reopened):
                blocked.append(jid)
                cast_blocks[jid] = f'{eid}：本回执链已用完{MAX_RESPONSE_REPAIRS}次自动返修，已保留结果。'
                continue
            if request.get('tail_dialogue_repair') and not explicitly_reopened:
                blocked.append(jid)
                continue
            if (job.get('status')=='FAILED' and job.get('stage')=='response_format'
                    and not tail_done.get(eid) and repair_attempts.get(eid,0)>=2 and totals[eid]<6
                    and self.engine._storyboard_publishable(p,job)):
                from .storyboard_repair import has_tail_dialogue_scope
                if has_tail_dialogue_scope(job):
                    tail_pending[eid]=jid
                    repair_sources[eid]=jid
                    retry_candidates.add(eid)
                    progressed=True
                    continue
            length_cut=job.get('stage') in ('failed','failed_before_dispatch') and '上游输出被截断：length' in str(job.get('error',''))
            if (job.get('status')=='FAILED' and (job.get('stage')=='response_format' or length_cut)
                and job.get('raw') and (explicitly_reopened or ('返修未改变分镜' not in str(job.get('error',''))
                    and '分镜返修没有修改' not in str(job.get('error',''))))
                and repair_attempts.get(job.get('episode_id'),0)<2
                and totals.get(job.get('episode_id'),0)<6
                and self.engine._storyboard_publishable(p,job)):
                repair_sources[job['episode_id']]=jid;retry_candidates.add(job['episode_id']);progressed=True;continue
            blocked.append(jid)
        # Earlier failed attempts for the same episode must not reserve its
        # slot after a newer retained candidate can continue. Never drop an
        # unknown upstream result: it still needs explicit reconciliation.
        unknown_episodes={j.get('episode_id') for j in jobs if j and j.get('status')=='UNKNOWN'}
        blocked=[jid for jid in blocked if not (self.store.state['jobs'].get(jid,{}).get('status')=='FAILED'
            and self.store.state['jobs'][jid].get('episode_id') in retry_candidates-unknown_episodes)]
        if progressed:flow['version']=p['version']
        if isolated:
            flow['storyboard_stopped_episodes']=isolated
        else:
            flow.pop('storyboard_stopped_episodes',None)
        flow.update(job_id=None,job_ids=blocked+active+waiting,storyboard_input_sha256=frozen or fingerprint)
        remaining=[(i,e['id']) for i,e in enumerate(p.get('episodes',[])) if text_completion.needs_board(p,e['id'])]
        flow['index']=len(p.get('episodes',[]))-len(remaining)
        if not remaining and not active and not waiting:
            flow.update(stage='video_prompts',status='ACTIVE',index=0,error=None,batch=0,job_id=None,job_ids=[])
            flow.pop('storyboard_input_sha256',None)
        else:
            reserved={j.get('episode_id') for j in jobs if j and j.get('id') in blocked+active+waiting}
            for existing in self.store.state['jobs'].values():
                eid=existing.get('episode_id')
                if (existing.get('project_id')==p['id'] and (existing.get('kind')=='storyboard' or existing.get('storyboard_after_translation'))
                    and existing.get('status') in ('QUEUED','RUNNING') and existing['id'] not in flow['job_ids']):
                    active.append(existing['id']);flow['job_ids'].append(existing['id']);reserved.add(eid)
            unknown_transport=sum(bool(j and j.get('id') in blocked and j.get('status')=='UNKNOWN') for j in jobs)>=2
            account_block=any(j and j.get('id') in blocked and provider_account_block(j) for j in jobs)
            # Repeated unconfirmed upstream outcomes signal a likely interface
            # outage. Let active work finish without fanning out paid work.
            schema_block = any(j and j.get('id') in blocked and storyboard_schema_rejected(j) for j in jobs)
            # Keep the stop active while the already submitted episodes finish.
            if schema_block:
                flow['storyboard_interface_block'] = '分镜请求格式被接口拒绝，剩余分镜已暂停发送。'
            elif not flow.get('storyboard_interface_block'):
                recent = time.time()-120
                empty_episodes = {j.get('episode_id') for j in jobs
                                  if j and j.get('id') in blocked and (j.get('finished_at') or 0) >= recent
                                  and storyboard_empty_truncation(j)}
                if len(empty_episodes) >= 2:
                    flow['storyboard_interface_block'] = '分镜接口连续返回空内容并报告截断，剩余分镜已暂停发送。'
            interface_detail = flow.get('storyboard_interface_block')
            if interface_detail and not active:
                flow.update(status='PAUSED',error=interface_detail)
                self.store.save()
                return copy.deepcopy(flow)
            slots=0 if unknown_transport or account_block or interface_detail else max(0,self.engine.storyboard_parallel_limit()-len(active))
            first_invalid=None
            has_ready=False
            for index,eid in remaining:
                if not slots:
                    break
                if eid in reserved:continue
                validation=self.engine.validation(p,eid)
                if not validation['ready']:
                    first_invalid=first_invalid or (eid,validation)
                    continue
                has_ready=True
                body={'kind':'storyboard','episode_id':eid,'expected_version':p['version'],
                      'request_id':'auto:'+flow['id']+':storyboard:'+str(index)+(':r'+str(flow['retry_count']) if flow.get('retry_count') else '')}
                if restricted_attempts.get(eid):body['request_id']+=':restricted'+str(restricted_attempts[eid])
                source_id=repair_sources.get(eid)
                if old_unscoped.get(eid) and not source_id:
                    input_blocks[eid]=eid+'：旧整集重跑已停用；原回执保留，需定位问题片段后继续。'
                    continue
                tail_source=bool(source_id and tail_pending.get(eid)==source_id)
                attempt=repair_attempts.get(eid,0)+1 if source_id else 0
                if source_id:
                    body['auto_repair_of_job_id']=source_id
                    body['require_bounded_storyboard_repair']=True
                    body['request_id']+=':repair:'+str(attempt)+':'+source_id
                    if replaced.get(eid):body['request_id']+=':current:'+replaced[eid]
                    if tail_source:
                        body['tail_dialogue_repair']=True
                        body['request_id']+=':tail'
                    repair_attempts[eid]=attempt
                    totals[eid]=totals.get(eid,0)+1
                try:
                    result=self._start_job(p['id'],body)
                    if source_id and reopened.get(eid)==source_id:
                        reopened.pop(eid,None)
                    flow['job_ids'].append(result['job']['id']);flow['version']=result['project']['version']
                    flow.get('board_restart_sources',{}).pop(eid,None)
                    if result['job']['status'] in ('QUEUED','RUNNING'):
                        slots-=1
                    if tail_source:
                        tail_done[eid]=result['job']['id']
                        tail_pending.pop(eid,None)
                except FlowError as exc:
                    if source_id:
                        repair_attempts[eid]=attempt-1
                        totals[eid]-=1
                        if exc.code in ('REPAIR_CAST_UNRESOLVED','REPAIR_SCOPE_INVALID','REPAIR_SOURCE_INVALID'):
                            if tail_source:
                                tail_pending.pop(eid,None)
                                tail_done[eid]=source_id
                            cast_blocks[source_id]=str(exc)
                            blocked.append(source_id)
                            flow['job_ids'].append(source_id)
                            continue
                    if exc.code=='STORYBOARD_BINDINGS_MISSING':
                        input_blocks[eid]=str(exc)
                        if source_id:
                            blocked.append(source_id)
                            flow['job_ids'].append(source_id)
                        continue
                    if exc.code=='JOB_IN_PROGRESS':
                        # A concurrent submission can occupy a slot after the
                        # snapshot. Retry scheduling on the next tick instead
                        # of pausing the whole flow or dispatching twice.
                        break
                    flow.update(status='PAUSED',error=str(exc));break
            if not active and not any(jid not in blocked for jid in flow['job_ids']):
                if isolated and set(blocked)==set(isolated.values()):
                    # A retry click is not a replacement job. Keep the previous
                    # error visible when the transport guard prevented dispatch.
                    for eid,jid in flow.get('board_restart_sources',{}).items():
                        if eid in isolated or not text_completion.needs_board(p,eid):continue
                        if jid not in self.store.state['jobs'] and hasattr(self.store,'load_scoped_jobs'):
                            self.store.load_scoped_jobs(project_id=p['id'],ids=[jid])
                        prior=self.store.state['jobs'].get(jid) or {}
                        if (prior.get('episode_id')==eid and prior.get('project_id')==p['id']
                                and independent_stop(flow,prior)):
                            isolated[eid]=jid
                            flow['job_ids'].append(jid)
                    first=next(iter(isolated.values()))
                    detail=next(iter(input_blocks.values()),None)
                    notice=stop_notice(flow,[self.store.state['jobs'][jid] for jid in isolated.values()])
                    flow.update(status='PAUSED',batch_stopped_job_id=first,version=p['version'],
                                error=notice+((' '+str(detail)) if detail else ''))
                elif blocked:
                    exhausted=next((self.store.state['jobs'][jid].get('episode_id') for jid in blocked
                        if self.store.state['jobs'].get(jid,{}).get('status')=='FAILED'
                        and totals.get(self.store.state['jobs'][jid].get('episode_id'),0)>=6),None)
                    from .transient_retry import RETRY_EXHAUSTED
                    transport_exhausted=next((j.get('episode_id') for j in jobs if j and j['id'] in blocked and j.get('service_retry_exhausted')),None)
                    cast_detail=next(iter(input_blocks.values()),None) or next((cast_blocks[jid] for jid in blocked if jid in cast_blocks),None)
                    flow.update(status='PAUSED',error=exhausted+'：自动分镜返修累计已达6次，已保留结果，请人工复核。' if exhausted else '接口额度或鉴权异常，请处理接口配置后继续。' if account_block else transport_exhausted+'：'+RETRY_EXHAUSTED if transport_exhausted else cast_detail or _BOARD_REMAINDER)
                elif input_blocks:
                    flow.update(status='PAUSED',error=next(iter(input_blocks.values())))
                elif first_invalid and not has_ready:
                    eid,validation=first_invalid
                    first=next((issue.get('message','技术引用待补') for issue in validation.get('issues',[]) if issue.get('severity')=='error'),'技术引用待补')
                    flow.update(status='PAUSED',error=eid+'：'+first+' 已有规划和分镜已保存。')
        self.store.save();return copy.deepcopy(flow)

    def _recover_storyboard_chain(self, project, flow, job, *, reconcile_cast=True, return_receipt=False):
        from .build_info import BUILD_ID
        from .text_results import TextResults
        episode = job.get('episode_id')
        current = project.get('storyboards', {}).get(episode)
        results = TextResults(self.engine)
        failed = flow.setdefault('storyboard_unusable_receipts', {})
        for _ in range(3):
            if (job.get('kind') != 'storyboard' or job.get('project_id') != project['id']
                    or job.get('episode_id') != episode):
                return False
            source_id = job['id']
            raw = job.get('raw')
            if raw and self.engine._storyboard_publishable(project, job):
                receipt = BUILD_ID + ':' + hashlib.sha256(raw.encode()).hexdigest()
            else:
                receipt = None
            if receipt and failed.get(source_id) != receipt:
                try:
                    result=results.save(project['id'], episode, {'expected_version':project['version'],
                        'expected_result_sha256':results.fingerprint(current),'source_job_id':source_id,
                        'request_id':'auto:'+flow['id']+':recover:'+source_id}, recover=True, compact=True,
                        reconcile_cast=reconcile_cast)
                except FlowError as exc:
                    if exc.code=='JOB_IN_PROGRESS' and return_receipt:
                        raise
                    if exc.code != 'STORYBOARD_TECHNICAL_FORMAT':
                        return False
                    failed[source_id] = receipt
                else:
                    return result['job'] if return_receipt else True
            parent = job.get('auto_repair_of_job_id')
            if not parent or parent == source_id:
                return False
            if parent not in self.store.state['jobs'] and hasattr(self.store, 'load_scoped_jobs'):
                self.store.load_scoped_jobs(project_id=project['id'], ids=[parent])
            job = self.store.state['jobs'].get(parent) or {}
        return False

    def _episode_job_applied(self, project, job):
        if job and job.get('kind') == 'video_prompts':
            from .storyboard_expansion import job_applied
            return job_applied(project, job)
        return self._storyboard_job_applied(project, job)

    @staticmethod
    def _retryable_job(job):
        return bool(job and (job.get('status') == 'FAILED' or
            (job.get('kind') == 'video_prompts' and job.get('status') == 'SUCCEEDED' and
             (job.get('published') or (job.get('expansion_coverage') or {}).get('stale_segment_ids')))))

    def _episode_job_complete_or_progressed(self, project, job):
        if self._episode_job_applied(project, job): return True
        if job and (job.get('expansion_coverage') or {}).get('stale_segment_ids'): return False
        if not job or job.get('kind') != 'video_prompts' or job.get('status') != 'SUCCEEDED' or not job.get('published'): return False
        from .storyboard_expansion import missing_segments
        missing = set(missing_segments(project, job.get('episode_id')))
        return any(sid not in missing for sid in job.get('segment_ids', []))

    def _only_background_prompt_revisions(self, project, previous_version, jobs, *, require_stream=False):
        """Accept media and this flow's own already-committed stream checkpoints."""
        current_version=project['version']
        if type(previous_version) is not int or previous_version>=current_version:
            return False
        reasons=self.store.connection.execute(
            'SELECT reason FROM revisions WHERE project_id=? AND version>=? AND version<?',
            (project['id'],previous_version,current_version)).fetchall()
        if len(reasons)!=current_version-previous_version:
            return False
        # finish_job may have saved complete segments before the retry timer
        # starts. No further rows are recovered by the coordinator on that tick.
        checkpoints=set()
        for job in jobs:
            if (not job or job.get('kind')!='video_prompts' or job.get('status')!='UNKNOWN'
                    or job.get('project_id')!=project['id'] or not job.get('id')
                    or ((job.get('artifacts') or {}).get('diagnostic') or {}).get('category')!='incomplete_stream'):
                continue
            coverage=job.get('expansion_coverage') or {}
            applied=coverage.get('applied_segment_ids')
            if (coverage.get('stream_incomplete') and applied and not coverage.get('stale_segment_ids')
                    and all(sid in (job.get('segment_ids') or []) for sid in applied)):
                checkpoints.add('partial_stream:'+job['id'])
        if require_stream and not any(row['reason'] in checkpoints for row in reasons):
            return False
        return all(row['reason']=='manual_media_jobs' or row['reason'].startswith('media_result:media_')
                   or row['reason'] in checkpoints for row in reasons)

    def _video_prompts_advance(self, flow, p):
        if (self._graph_enabled(flow) and not flow.get('langgraph_complete')
                and not flow.get('job_id') and not flow.get('job_ids')):
            if not flow.get('langgraph_handoff'):
                flow['langgraph_handoff']=True
                self.store.save()
            return copy.deepcopy(flow)
        from .storyboard_expansion import PLAN_CONTRACT, plan_current, scheduled_missing_segments
        ids=_flow_job_ids(flow)
        jobs=[self.store.state['jobs'].get(jid) for jid in ids]
        stale=[e['id'] for e in p.get('episodes',[]) if (p.get('storyboards',{}).get(e['id']) or {}).get('contract')==PLAN_CONTRACT and not plan_current(p,e['id'])]
        if stale:
            completed=next((j for j in jobs if j and j.get('kind')=='restricted_rewrite'
                            and j.get('status')=='SUCCEEDED' and j.get('published')),None)
            if completed and set(stale)=={completed.get('episode_id')}:
                eid=completed.get('episode_id')
                flow['video_prompt_seen_episodes']=[v for v in flow.get('video_prompt_seen_episodes',[]) if v!=eid]
                flow.setdefault('auto_expansion_repairs',{}).pop(eid,None)
                flow.setdefault('auto_expansion_sources',{}).pop(eid,None)
                flow.update(stage='storyboard',status='ACTIVE',error=None,version=p['version'],job_id=None,
                    job_ids=[j['id'] for j in jobs if j and j.get('status') in ('RUNNING','QUEUED')],
                    storyboard_input_sha256=self.engine.storyboard_input_fingerprint(p))
                self.store.save();return copy.deepcopy(flow)
            flow.update(status='PAUSED', error='分镜输入已变化，请检查后继续。')
            self.store.save(); return copy.deepcopy(flow)
        from .text_atomic import independent_stop, stop_notice
        active=[]; waiting=[]; blocked=[]; progressed=False;waiting_restriction=False
        isolated=[]
        attempts=flow.setdefault('auto_expansion_repairs',{})
        sources=flow.setdefault('auto_expansion_sources',{})
        restricted_attempts=flow.setdefault('auto_restricted_rewrites',{})
        seen=set(flow.get('video_prompt_seen_episodes',[]))
        for jid,job in zip(ids,jobs):
            if not job:
                blocked.append(jid); continue
            eid=job.get('episode_id')
            if jid in flow.get('service_retry_deadlines', {}):
                waiting.append(jid); continue
            if job.get('status') in ('QUEUED','RUNNING'):
                active.append(jid)
                if job.get('kind')=='restricted_rewrite':waiting_restriction=True
                continue
            diagnostic=(job.get('artifacts') or {}).get('diagnostic') or {}
            if independent_stop(flow,job):
                if job.get('kind')=='video_prompts' and job.get('status')=='FAILED':
                    from .text_atomic import recover_expansion_pair
                    checked=flow.setdefault('expansion_checked_retry',{})
                    if checked.get(eid)!=jid and not self._episode_job_applied(p,job):
                        recover_expansion_pair(self,flow,p,job)
                        checked[eid]=jid
                if self._episode_job_applied(p,job):
                    progressed=True
                else:
                    isolated.append(job)
                    blocked.append(jid)
                continue
            # Recover complete rows from historical interrupted receipts too.
            # The UNKNOWN job remains blocked until the upstream outcome is resolved.
            if (job.get('kind')=='video_prompts' and job.get('status')=='UNKNOWN'
                    and diagnostic.get('category')=='incomplete_stream'
                    and hasattr(self.engine,'_recover_video_stream_prefix')):
                if self.engine._recover_video_stream_prefix(p,job):progressed=True
            if self._episode_job_applied(p,job):
                progressed=True; continue
            coverage=job.get('expansion_coverage') or {}
            known_partial=(job.get('status')=='SUCCEEDED' and job.get('published') and not coverage.get('stale_segment_ids')
                and (bool(coverage) or self._episode_job_complete_or_progressed(p,job)))
            known_format_failure=(job.get('status')=='FAILED' and job.get('stage')=='response_format' and bool(job.get('raw')))
            if known_partial and p['version'] != flow['version']:
                revisions=self.store.connection.execute(
                    'SELECT reason FROM revisions WHERE project_id=? AND version>=? AND version<?',
                    (p['id'], flow['version'],p['version'])).fetchall()
                if len(revisions)==p['version']-flow['version'] and all(
                        row['reason']=='job_result:video_prompts' for row in revisions):
                    progressed=True
            if known_partial or known_format_failure:
                # Review a complete archived receipt with the current shot
                # contract once before asking the provider for any correction.
                replayed=flow.setdefault('expansion_receipt_replayed',{})
                if replayed.get(eid)!=jid:
                    from .storyboard_expansion import missing_segments
                    self._reuse_expansion_receipts(flow,p,eid,missing_segments(p,eid),only_job=jid)
                    replayed[eid]=jid
                sources[eid]=jid
                progressed=True; continue
            blocked.append(jid)
        if progressed or self._only_background_prompt_revisions(p,flow['version'],jobs):
            flow['version']=p['version']
        flow.update(job_id=None,job_ids=blocked+active+waiting)
        remaining=scheduled_missing_segments(p, self.engine)
        flow['index']=len(p.get('episodes',[]))-len(remaining)
        if not remaining and not active and not waiting:
            text_completion.handoff(p, self.engine, flow, expansion_missing={})
        elif p['version']!=flow['version']:
            flow.update(status='PAUSED',error='项目已被修改，请检查分镜后继续。')
        else:
            reserved={j.get('episode_id') for j in jobs if j and j.get('id') in blocked+active+waiting}
            for existing in self.store.state['jobs'].values():
                eid=existing.get('episode_id')
                if (existing.get('project_id')==p['id'] and existing.get('kind')=='video_prompts'
                    and existing.get('status') in ('QUEUED','RUNNING') and eid not in reserved):
                    active.append(existing['id']);flow['job_ids'].append(existing['id']);reserved.add(eid);seen.add(eid)
            candidates=[row for row in remaining if row[1] not in reserved]
            unknown_transport=sum(bool(j and j.get('id') in blocked and j.get('status')=='UNKNOWN') for j in jobs)>=2
            account_block=any(j and j.get('id') in blocked and provider_account_block(j) for j in jobs)
            slots=0 if unknown_transport or account_block or waiting_restriction else max(0,self.engine.storyboard_parallel_limit()-len(active))
            deferred=flow.setdefault('expansion_deferred',{})
            for eid in list(deferred):
                if not any(item[1]==eid for item in remaining) or attempts.get(eid,0)<self._repair_budget(flow,eid):
                    deferred.pop(eid,None)
            runnable=[]
            for index,eid,segments in candidates:
                if eid in seen and attempts.get(eid,0)>=self._repair_budget(flow,eid):
                    replayed_revision=flow.setdefault('expansion_deferred_receipt_contracts',{})
                    from .shot_text_literals import CONTRACT as receipt_contract
                    if deferred.get(eid)!=segments or replayed_revision.get(eid)!=receipt_contract:
                        segments=self._reuse_expansion_receipts(flow,p,eid,segments)
                        replayed_revision[eid]=receipt_contract
                    if segments:
                        deferred[eid]=list(segments)
                    else:
                        deferred.pop(eid,None)
                    continue
                runnable.append((index,eid,segments))
            for index,eid,segments in runnable[:slots]:
                repair=eid in seen
                attempt=attempts.get(eid,0)+1 if repair else 0
                token=hashlib.sha256('\0'.join(segments).encode()).hexdigest()[:16]
                body={'kind':'video_prompts','episode_id':eid,'segment_ids':segments,'expected_version':p['version'],
                    'request_id':'auto:'+flow['id']+':video_prompts:'+str(index)+':'+token+':r'+str(flow.get('retry_count',0))+(':auto'+str(attempt) if repair else '')}
                if restricted_attempts.get(eid):body['request_id']+=':restricted'+str(restricted_attempts[eid])
                if repair and sources.get(eid):body['auto_repair_of_job_id']=sources[eid]
                try:
                    result=self._start_job(p['id'],body)
                except FlowError as exc:
                    if exc.code!='JOB_IN_PROGRESS':
                        flow.update(status='PAUSED',error=str(exc))
                    break
                seen.add(eid)
                if repair:attempts[eid]=attempt
                flow['job_ids'].append(result['job']['id']);flow['version']=result['project']['version']
            flow['video_prompt_seen_episodes']=sorted(seen)
            if deferred and not runnable and not flow['job_ids']:
                flow.update(status='PAUSED',error='其余可运行集已处理，待补集可按需增加次数。')
            if blocked and not any(jid not in blocked for jid in flow['job_ids']) and (
                    unknown_transport or account_block or (not runnable and not waiting_restriction)):
                from .transient_retry import RETRY_EXHAUSTED
                if isolated and {j['id'] for j in isolated}==set(blocked):
                    flow.update(status='PAUSED',version=p['version'],batch_stopped_job_id=isolated[0]['id'],
                                error=stop_notice(flow,isolated))
                    self.store.save()
                    return copy.deepcopy(flow)
                transport_exhausted=next((j.get('episode_id') for j in jobs if j and j['id'] in blocked and j.get('service_retry_exhausted')),None)
                flow.update(status='PAUSED',error='接口额度或鉴权异常，请处理接口配置后继续。' if account_block else transport_exhausted+'：'+RETRY_EXHAUSTED if transport_exhausted else '部分视频提示词结果待处理；其他已完成结果已保存。')
        self.store.save()
        return copy.deepcopy(flow)

    def _submit(self, flow, body):
        try:
            if flow.get('manual_plan_request_id') and not flow.get('initial_job_id'):
                body = {**body, 'request_id':flow['manual_plan_request_id']}
            result = self._start_job(flow['project_id'], body)
            flow['job_id'] = result['job']['id']
            flow['version'] = result['project']['version']
        except Exception as exc:
            flow.update(status='PAUSED', error=str(exc))
