"""One authorized retry of unavailable service or a prematurely ended text stream."""
import copy
import time
import uuid
from .store import FlowError
from .text_tasks import recoverable_receipt

RETRY_DELAY_SECONDS=30
MAX_SERVICE_RETRIES=1
RETRY_EXHAUSTED='接口自动重试已用完；原请求和回执已保留，请核对结果与费用后处理。'


def temporary_service_error(diagnostic):
    if diagnostic.get('http_status') in (401, 402, 403):
        return False
    if diagnostic.get('category') not in ('provider_error', 'http_error', 'upstream_unavailable'):
        return False
    upstream = diagnostic.get('upstream_error') or {}
    message = str(upstream.get('message', '')).lower()
    return (diagnostic.get('http_status') in (502, 503, 504)
            or upstream.get('code') in ('service_unavailable', 'model_unavailable', 'overloaded_error')
            or 'model service is temporarily unavailable' in message)


def interrupted_response(diagnostic):
    """User-authorized duplicate-charge risk applies to response interruption only."""
    if diagnostic.get('http_status') not in (None, 200):return False
    if not (diagnostic.get('request_sent') or diagnostic.get('dispatch_started')):return False
    category=diagnostic.get('category')
    if category=='incomplete_stream':return True
    if category not in ('connection_error','timeout'):
        return False
    phase = diagnostic.get('phase')
    if phase == 'read_response':
        return True
    return (phase == 'connect_or_wait_headers' and diagnostic.get('http_status') is None
            and diagnostic.get('dispatch_started') is True and diagnostic.get('request_sent') is True)

def relationship_interruption(flow, job, diagnostic):
    """An interrupted, unsaved first-pass batch still owned by this flow."""
    return bool(job.get('kind') == 'plan_rel_batch' and job.get('status') == 'UNKNOWN'
                and not job.get('published') and job.get('batch_episode_ids')
                and flow.get('stage') == 'plan' and flow.get('plan_phase') == 'relationships'
                and flow.get('job_id') == job.get('id') and not flow.get('job_ids')
                and not job.get('relationship_recheck') and not job.get('auto_repair_of_job_id')
                and not (job.get('request') or {}).get('relationship_scene_patch')
                and interrupted_response(diagnostic))


def relationship_retry_scope(flow, job, diagnostic):
    """Reduce a first-pass batch after an empty connection failure before headers."""
    batch = job.get('batch_episode_ids') or []
    if (not relationship_interruption(flow, job, diagnostic) or len(batch) < 2
            or job.get('raw') or diagnostic.get('partial_content_chars')
            or diagnostic.get('phase') != 'connect_or_wait_headers'):
        return []
    return batch[:max(1, len(batch) // 2)]


def retain_relationship_scope(flow, source, ceiling):
    batch = source['batch_episode_ids']
    flow['relationship_repair_pending_ids'] = list(dict.fromkeys([
        *(flow.get('relationship_repair_pending_ids') or []), *batch,
    ]))
    size = min(ceiling, flow.get('relationship_batch_size') or ceiling,
               flow.get('relationship_retry_batch_size') or ceiling)
    flow['relationship_retry_batch_size'] = size
    return size


def record_relationship_split(flow, source, scope):
    size = retain_relationship_scope(flow, source, len(scope))
    flow.setdefault('automatic_batch_reductions', []).append({
        'source_job_id': source['id'], 'episode_ids': list(source['batch_episode_ids']),
        'new_batch_size': size, 'reason': 'connection_before_headers',
    })


def _legacy_relationship_schema_limit(job, diagnostic):
    if (job.get('kind') != 'plan_rel_batch' or diagnostic.get('http_status') != 400
            or not _needs_current_planning_request(job)):
        return False
    error = diagnostic.get('upstream_error') or {}
    message = f"{error.get('message', '')} {str(job.get('raw') or '')[:2500]}".lower()
    return 'schema' in message and 'enum values' in message and ('at most' in message or 'too many' in message)


def _scope_retry_instructions(job):
    request = job.get('request') or {}
    system = request.get('system')
    if not isinstance(system, str):
        return
    skill = job.get('skill_snapshot') or {}
    expected_stage = {'plan_catalog':'assets', 'storyboard':'storyboard', 'asset_prompts':'asset_image'}.get(job.get('kind'))
    content = skill.get('content')
    if content and not skill.get('builtin') and skill.get('stage') != expected_stage:
        suffix = '\n用户选择的附加Skill（不替代固定输出协议）：\n' + content
        if system.endswith(suffix):
            system = system[:-len(suffix)]
            from .native import digest
            job['skill_snapshot'] = {'stage':job['kind'], 'id':'builtin', 'builtin':True, 'content':'', 'sha256':digest(system)}
    if job.get('kind') == 'storyboard':
        from .shot_count_policy import current_text, current_format
        system = current_text(system)
        if 'response_format' in request:
            request['response_format'] = current_format(request['response_format'])
        if request.get('plan_contract') or 'SPATIAL_CONTINUITY_PLAN_V1:' in system or 'director_plan' in system:
            from .storyboard_prompt_contract import current_spatial_rules
            system = current_spatial_rules(system)
        if request.get('patch_contract'):
            from .storyboard_repair import refresh_repair_identity
            request['system'] = system
            refresh_repair_identity(request)
            system = request['system']
    elif job.get('kind') == 'video_prompts':
        from .storyboard_expansion import current_continuity_instructions, scope_previous_states
        system = current_continuity_instructions(system)
        scope_previous_states(request.get('payload', {}).get('segments', []),
                              job.get('input_snapshot') or {}, job.get('episode_id'))
    elif job.get('kind') == 'asset_prompts':
        from .assets import COSTUME_DESIGN
        payload = request.get('payload', {})
        directory = payload.get('render_rule_directory', {})
        people = [r for r in payload.get('assets', [])
                  if (r.get('asset') or {}).get('asset_type') in ('LOOK','CHARACTER','GROUP')]
        if any(COSTUME_DESIGN not in r.get('render_rules', directory.get(r.get('render_rule_ref'), '')) for r in people):
            system = system.replace('Expand only the locked design; do not select, repair or redesign garments or invent missing design decisions.',
                                    'Realize the approved design; use the asset-specific render_rules for unspecified execution details.')
            if COSTUME_DESIGN not in system:
                system += ' For character and group clothing only: ' + COSTUME_DESIGN
    request['system'] = system


def _recover_retained(auto,flow,project,source):
    """Use the local publication path before considering a second dispatch."""
    kind=source['kind'];engine=auto.engine;jid=source['id'];pid=project['id']
    if kind == 'storyboard':
        recovered = auto._recover_storyboard_chain(project, flow, source)
        if recovered:
            flow['version'] = project['version']
        return recovered
    if not source.get('raw'):return False
    try:
        if (kind=='plan_catalog' and source['status']=='UNKNOWN'
                and (source.get('request') or {}).get('catalog_coverage_repair')
                and engine.recover_catalog_patch_prefix(project,source)):
            flow['version']=project['version']
            return True
        if kind=='video_prompts':
            from .storyboard_expansion import job_applied
            if engine._recover_video_stream_prefix(project,source):
                flow['version']=project['version']
                auto.store.save()
            return job_applied(project,source)
        if recoverable_receipt(source):
            if flow.get('fresh_plan_no_failed_reuse') and kind.startswith('plan'):
                from .catalog_continuation import current_planning_receipt
                if not current_planning_receipt(flow,source):return False
            engine.reassemble_plan(pid,{'expected_version':project['version'],'source_job_id':jid,'_compact_result':True})
            return True
    except FlowError:
        pass
    return False


def _needs_current_planning_request(source):
    request=source.get('request') or {}
    if source['kind']=='plan_catalog':
        if request.get('catalog_wardrobe_finalize') and (request.get('payload') or {}).get('wardrobe_retry_feedback'):
            return False
        return not request.get('catalog_location_scope_contract')
    if source['kind']=='plan_rel_batch':
        from .planning_batches import RELATIONSHIP_WIRE_CONTRACT
        return request.get('relationship_wire_contract') != RELATIONSHIP_WIRE_CONTRACT
    return False


def _usable_storyboard_rows(source):
    if not source.get('raw'):
        return False
    from .storyboard_repair import bounded_repair, retained_candidate, retained_prefix
    from .response_json import decode_response
    try:
        _, raw=retained_candidate(source)
        try:
            root=decode_response(raw)[0]
        except ValueError:
            root=retained_prefix(raw)
        request=source.get('request') or {}
        if bounded_repair(request) and root==request.get('candidate_before_patch'):
            return False  # no new usable fragment; the same bounded transport retry is safe
        return bool(isinstance(root,dict) and root.get('segments'))
    except (ValueError,KeyError,TypeError):
        return False


def copy_request_job(source,request_id,*,legacy_instructions=False):
    # Preserve the request and repair scope without failed output or accounting.
    fields = ('project_id', 'kind', 'episode_id', 'asset_ids', 'batch_episode_ids', 'segment_ids',
              'requested_segment_ids', 'base_version', 'request', 'input_snapshot', 'provider_identity',
              'skill_snapshot', 'auto_repair_of_job_id', 'restriction_source_job_id', 'restriction_basis_job_id',
              'catalog_reconcile', 'catalog_review_only', 'catalog_scope_only', 'catalog_wardrobe_retry_of_job_id',
              'relationship_recheck', 'expansion_input_sha256',
              'storyboard_input_sha256', 'storyboard_target_sha256', 'storyboard_effective_sha256',
              'storyboard_language_sha256', 'preflight_scene_cast', 'dialogue_supplement_expansion',
              'catalog_wardrobe_finalize', 'catalog_gap_ids','episode_input_rules')
    job = {k: copy.deepcopy(source[k]) for k in fields if k in source}
    # A new attempt keeps the original data, scope and protocol.
    # Migrate known legacy instructions only on its private copy.
    if legacy_instructions:_scope_retry_instructions(job)
    next_id = 'JOB_' + uuid.uuid4().hex
    job.update(id=next_id, request_id=request_id, status='QUEUED', stage='queued',
               created_at=time.time(), started_at=None, finished_at=None, usage={}, error=None,
               raw_available=False, dispatch_count=0, published=False)
    return job


def retry_flow_jobs(auto, flow, project):
    """Called under the project's write transaction; replace only active job pointers."""
    from .maintenance import require_writable
    store = auto.store
    ids = list(dict.fromkeys(([flow['job_id']] if flow.get('job_id') else []) + flow.get('job_ids', [])))
    deadlines=flow.get('service_retry_deadlines',{})
    stale_deadlines=set(deadlines)-set(ids)
    for jid in stale_deadlines:deadlines.pop(jid)
    changed=bool(stale_deadlines)
    for jid in ids:
        source = store.state['jobs'].get(jid)
        diagnostic=(source.get('artifacts') or {}).get('diagnostic') or {} if source else {}
        stream_retry=bool(source and source.get('status')=='UNKNOWN' and interrupted_response(diagnostic))
        before_send_network = (diagnostic.get('category') in ('connection_error', 'timeout')
            and diagnostic.get('http_status') is None and not diagnostic.get('request_sent')
            and not diagnostic.get('dispatch_started'))
        if before_send_network and hasattr(store,'connection'):
            dispatch=store.connection.execute('SELECT physical FROM dispatches WHERE job_id=?',(jid,)).fetchone()
            if dispatch and dispatch[0]:before_send_network=False
        # A durable dispatch reservation precedes opening the connection. It
        # does not contradict a verified failure in the initial TLS handshake.
        if (diagnostic.get('phase') == 'tls_handshake' and diagnostic.get('request_sent') is False
                and diagnostic.get('category') == 'connection_error' and not diagnostic.get('http_status')
                and not diagnostic.get('partial_content_chars') and not (source or {}).get('raw')):
            before_send_network = True
        schema_retry = bool(source and _legacy_relationship_schema_limit(source, diagnostic))
        service_retry=bool(source and source.get('status')=='FAILED'
                           and (temporary_service_error(diagnostic) or before_send_network or schema_retry))
        if (not source or not (stream_retry or service_retry) or source.get('published')
                or source.get('kind', '').startswith('media_')
                ):
            if deadlines.pop(jid,None) is not None:changed=True
            continue
        identity = source.get('provider_identity') or {}
        provider = auto.engine.provider
        profile = provider.profile()
        matches = getattr(provider,'matches_frozen_identity',None)
        if any(profile.get(k) != v for k, v in identity.items()) and not (matches and matches(identity,profile)):
            if flow.get('service_retry_deadlines', {}).pop(jid, None) is not None: store.save()
            continue
        if source['kind'] == 'storyboard':
            current = auto.engine._storyboard_publishable(project, source)
        elif source['kind'] == 'video_prompts':
            from .storyboard_expansion import inputs_current, segment_rows
            board = project.get('storyboards', {}).get(source.get('episode_id')) or {}
            planned = {sid for sid, _ in segment_rows(board)}
            current = (source.get('project_id') == project['id']
                       and planned.issuperset(source.get('segment_ids') or ())
                       and inputs_current(project, source))
        else:
            current = project['version'] == source.get('base_version')
        if not current:
            if flow.get('service_retry_deadlines', {}).pop(jid, None) is not None: store.save()
            continue
        if stream_retry and source['kind'] == 'plan_catalog':
            from .catalog_interruption import review_contract_issues
            issues = review_contract_issues(source.get('request') or {}, source.get('raw'))
            if issues:
                # Transport failure does not erase confirmed local contract faults.
                # Keep the immutable receipt; do not send the same invalid task again.
                source['retry_blocked_issues'] = issues
                source['retry_blocked_reason'] = '目录回执已有明确核对格式问题，须修正请求后再执行，未自动重发。'
                flow.update(status='PAUSED', error=source['retry_blocked_reason'])
                flow['service_retry_deadlines'] = {}
                store.save()
                return False
        from .catalog_continuation import eligible as recoverable_catalog
        can_recover = source.get('raw') or (source['kind']=='storyboard' and source.get('auto_repair_of_job_id'))
        if (stream_retry or recoverable_catalog(source)) and can_recover and not source.get('service_retry_recovery_checked'):
            source['service_retry_recovery_checked']=True
            changed=True
            if _recover_retained(auto,flow,project,source):
                deadlines.pop(jid,None)
                continue
        pending_video_segments=None
        if source['kind']=='video_prompts':
            from .storyboard_expansion import missing_segments
            missing=set(missing_segments(project,source['episode_id']))
            pending_video_segments=[sid for sid in source['segment_ids'] if sid in missing]
            if not pending_video_segments:
                # Current project coverage satisfies the request. The original
                # provider result and any unresolved charge stay in history.
                if deadlines.pop(jid,None) is not None:changed=True
                continue
            if len(pending_video_segments)<len(source['segment_ids']):
                payload=(source.get('request') or {}).get('payload') or {}
                rows=payload.get('segments') or []
                if any(row.get('repair_shot_keys') and row.get('segment_id') in pending_video_segments for row in rows):
                    # The normal builder may lose the original shot limits
                    # when an interrupted scoped request returned no rows.
                    reason='待补分镜段包含已限定的镜头范围，原回执保留供核对，未自动重发。'
                    if deadlines.pop(jid,None) is not None:changed=True
                    if source.get('retry_blocked_reason')!=reason:
                        source['retry_blocked_reason']=reason
                        changed=True
                    continue
        contract=(source.get('request') or {}).get('catalog_task_contract') or {}
        retry_limit=contract.get('transport_retry_limit',MAX_SERVICE_RETRIES)
        retry_delay=contract.get('transport_retry_delay_seconds',RETRY_DELAY_SECONDS)
        relation_scope = relationship_retry_scope(flow, source, diagnostic)
        # Another automatic attempt is only justified by a strictly smaller
        # relationship scope. The chain therefore terminates at one episode.
        if not relation_scope and (source.get('service_retry_of_job_id') or source.get('service_retry_attempt',0)>=retry_limit):
            if deadlines.pop(jid,None) is not None:changed=True
            if not source.get('service_retry_exhausted'):
                source['service_retry_exhausted']=True
                changed=True
            continue
        deadlines = flow.setdefault('service_retry_deadlines', {})
        if jid not in deadlines:
            deadlines[jid] = time.time() + retry_delay
            store.save()
            changed = True
            continue
        if time.time() < deadlines[jid]:
            continue
        deadlines.pop(jid, None)
        require_writable(store.root)
        request_id = 'service-retry:' + jid + ':1'
        key = project['id'] + ':' + request_id
        next_id = store.state['requests'].get(key)
        if not next_id:
            request=source.get('request') or {}
            original=request.get('original_request',request)
            from .storyboard_input_projection import missing_scene_bindings
            from .storyboard_repair import bounded_repair
            if source['kind']=='storyboard' and (_usable_storyboard_rows(source)
                    or ((request.get('patch_contract') or source.get('auto_repair_of_job_id')) and not bounded_repair(request))):
                # Never clone a full packet once usable episode fragments exist.
                # An unscoped or unrecoverable source stays in history unsent.
                try:
                    result=auto._start_job(project['id'],{'kind':'storyboard','episode_id':source['episode_id'],
                        'expected_version':project['version'],'request_id':request_id,'expected_provider_mode':profile['mode'],
                        'auto_repair_of_job_id':jid,'require_bounded_storyboard_repair':True})
                except FlowError as exc:
                    if exc.code=='JOB_IN_PROGRESS':
                        deadlines[jid]=time.time()+1
                    else:
                        source['service_retry_exhausted']=True
                        source['retry_blocked_reason']=str(exc)
                    changed=True
                    continue
                next_id=result['job']['id'];job=store.state['jobs'][next_id]
            elif source['kind']=='storyboard' and not request.get('patch_contract') and missing_scene_bindings(original.get('payload',{})):
                try:
                    result=auto._start_job(project['id'],{'kind':'storyboard','episode_id':source['episode_id'],
                        'expected_version':project['version'],'request_id':request_id,
                        'expected_provider_mode':profile['mode']})
                except FlowError as exc:
                    if exc.code=='JOB_IN_PROGRESS':
                        deadlines[jid]=time.time()+1
                    elif exc.code=='STORYBOARD_BINDINGS_MISSING':
                        source['service_retry_exhausted']=True
                        source['retry_blocked_reason']=str(exc)
                    else:
                        raise
                    changed=True
                    continue
                next_id=result['job']['id'];job=store.state['jobs'][next_id]
            elif pending_video_segments is not None and len(pending_video_segments)<len(source['segment_ids']):
                before=project['version']
                try:
                    result=auto._start_job(project['id'],{'kind':'video_prompts','episode_id':source['episode_id'],
                        'segment_ids':pending_video_segments,'expected_version':project['version'],'request_id':request_id,
                        'expected_provider_mode':profile['mode'],'auto_repair_of_job_id':jid})
                except FlowError as exc:
                    if exc.code!='JOB_IN_PROGRESS':raise
                    deadlines[jid]=time.time()+1
                    changed=True
                    continue
                next_id=result['job']['id'];job=store.state['jobs'][next_id]
                # Rebuilding a subset checkpoints the project, unlike cloning
                # a request. Acknowledge only this write, never earlier edits.
                if (flow.get('version')==before and project['version']==before+1
                        and job.get('base_version')==project['version']):
                    flow['version']=project['version']
            elif relation_scope or _needs_current_planning_request(source):
                body={'kind':source['kind'],'expected_version':project['version'],'request_id':request_id,
                      'expected_provider_mode':profile['mode']}
                if (source.get('request') or {}).get('catalog_wardrobe_finalize'):body['catalog_wardrobe_finalize']=True
                for field in ('batch_episode_ids','catalog_scope_only','catalog_reconcile','catalog_review_only',
                              'relationship_recheck','auto_repair_of_job_id','require_targeted_catalog_repair'):
                    if source.get(field) is not None:body[field]=copy.deepcopy(source[field])
                if source['kind']=='plan_catalog':
                    if body.get('auto_repair_of_job_id'):
                        # The child inherits these from the source, not caller-supplied flags.
                        body.pop('catalog_reconcile',None)
                        body.pop('catalog_review_only',None)
                    elif body.get('batch_episode_ids') and not body.get('catalog_reconcile') and not body.get('catalog_wardrobe_finalize'):
                        body['catalog_scope_only']=True
                if relation_scope:
                    body['batch_episode_ids'] = relation_scope
                try:
                    result=auto._start_job(project['id'],body)
                except FlowError as exc:
                    if exc.code == 'JOB_IN_PROGRESS':
                        deadlines[jid] = time.time() + 1
                        changed = True
                        continue
                    flow.update(status='PAUSED',error='无法按当前规则重建原范围请求：'+str(exc))
                    store.save()
                    return False
                next_id=result['job']['id'];job=store.state['jobs'][next_id]
                if relation_scope:
                    record_relationship_split(flow, source, relation_scope)
            else:
                job=copy_request_job(source,request_id,legacy_instructions=True)
                next_id=job['id']
                store.state['jobs'][next_id] = job
                store.state['requests'][key] = next_id
            job.update(service_retry_attempt=source.get('service_retry_attempt',0)+1,service_retry_of_job_id=jid,
                       service_retry_policy=('authorized_interrupted_response' if stream_retry else
                                             'relationship_schema_limit' if schema_retry else 'explicit_upstream_unavailable'),
                       accepted_duplicate_charge=stream_retry)
        source['service_retry_job_id'] = next_id
        if flow.get('job_id') == jid:
            flow['job_id'] = next_id
        if 'job_ids' in flow:
            flow['job_ids'] = [next_id if value == jid else value for value in flow['job_ids']]
        flow.setdefault('service_retries', {})[jid] = next_id
        if stream_retry and not any(r.get('source_job_id')==jid for r in flow.get('retry_authorizations',[])):
            flow.setdefault('retry_authorizations',[]).append({'source_job_id':jid,'retry_job_id':next_id,
                'accepted_duplicate_charge':True,'policy':'authorized_interrupted_response',
                'created_at':time.time(),'project_version':project['version']})
        flow['error'] = None
        changed = True
    if changed:
        store.save()
    return bool(flow.get('service_retry_deadlines'))
