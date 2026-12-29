"""Director plans, scoped repairs and the locked per-episode result."""
import copy
import json
from . import native, visual_style
from . import assets as asset_library
from .store import FlowError


def request(engine, p, episode_id, include_reference_status, prepared_episode):
    from .storyboard_prompt_contract import planning_rules
    from .storyboard_coverage import INSTRUCTION, MARKER as ACTION_POLICY
    from .storyboard_source_bindings import INSTRUCTION as ACTOR_INSTRUCTION
    req=prepared_episode if prepared_episode is not None else native.storyboard_request(p,episode_id,defer_guide=True)
    from .storyboard_input_projection import missing_scene_bindings
    if include_reference_status:
        from .media import MediaService
        from .storyboard_input_projection import attach_scene_image_status
        attach_scene_image_status(req['payload'], MediaService(engine), p, episode_id)
    from .presence import presence_type
    scene_rows=p['relationships']['episodes'][episode_id]['scenes']
    req['payload']['respect_nonvisual_presence']=True
    req['payload']['locked_scene_cast_ids']=[
        row['scene_id'] for row in scene_rows
        if all(person.get('presence_type') and presence_type(person) for person in row.get('people', []))
    ]
    req['system']=planning_rules(req['system'])+INSTRUCTION+ACTOR_INSTRUCTION
    req['require_visible_evidence']=True
    req['source_action_coverage']=ACTION_POLICY
    from .storyboard_expansion import PLAN_CONTRACT
    req['plan_contract']=PLAN_CONTRACT
    from .scene_timeline import POLICY as TIMELINE
    req['scene_timeline_policy']=TIMELINE
    from .video_format import aspect
    req['frame_aspect']=aspect(p)
    from .scene_reference_integrity import prepare as prepare_scene_references
    prepare_scene_references(req, project=p)
    from .storyboard_cast_repair import source_additions, request_with_additions
    from .scene_prop_repair import selected_ids, source_additions as source_prop_additions, project_bound_assets
    selected=selected_ids(p)
    prop_additions = source_prop_additions(req, selected_ids=selected)
    additions = source_additions(req) + prop_additions
    if additions:
        req = request_with_additions(req, additions)
        req['preflight_scene_cast'] = additions
    project_bound_assets(req['payload'],selected)
    from .screenplay_timing import prepare as prepare_screenplay_timing
    prepare_screenplay_timing(req)
    from .source_content import prepare_actions
    prepare_actions(req)
    req['system'] += '\nWhen a turn carries source_listener, address that person or group. For a group leave addressee_ref null and address the people present.'
    from .shot_identity import prepare as prepare_shot_identity
    prepare_shot_identity(req)
    from .dialogue_continuation import prepare as prepare_continuation
    prepare_continuation(req['payload'])
    from .storyboard_cut_points import use_current
    use_current(req)
    from .video_reference_binding import BUDGET_POLICY
    req['reference_budget_policy']=BUDGET_POLICY
    req['reference_budget_catalog']=asset_library.catalog(p)
    from .storyboard_wire_ownership import mark
    mark(req)
    if prop_additions:
        from .storyboard_input_projection import constrain_storyboard_prop_schema
        constrain_storyboard_prop_schema(req['payload'], req['response_format'], restore_empty=True)
    from .storyboard_cast_repair import restrict_candidates
    restrict_candidates(req)
    from .source_content import prepare_final_addresses
    prepare_final_addresses(req['payload'], (p.get('draft') or {}).get('analysis_materials'))
    req['direct_address_policy']=1
    req['ordered_phrase_menu']=True
    from .storyboard_repair import paced_payload
    req['payload']=paced_payload(req['payload'])
    binding_issues = missing_scene_bindings(req['payload'])
    if binding_issues:
        raise FlowError('STORYBOARD_BINDINGS_MISSING','分镜派发前发现场次绑定缺口：'+binding_issues[0]['message'],
                        422, {'issues':binding_issues})
    # Describe the fields the director actually receives. Keep the local
    # schema for reconstruction and receipts; it uses different field names.
    from .director_brief import render, MARKER
    from .storyboard_scene_scope import scopes
    from . import cinematic_direction as cinema
    if cinema.enabled(p):
        req[cinema.KEY] = cinema.VERSION
    if req['payload'].get('task_mode') == 'PLAN_EPISODE' and scopes(req):
        req['director_instruction'] = MARKER
        req['single_speech_route'] = True
        req['system'] = render(req['payload'],req['frame_aspect'], cinematic=cinema.enabled(p))
    elif cinema.enabled(p):
        req['system'] += '\n' + cinema.planning(req['payload'])
    return {k:v for k,v in req.items() if k!='context'}


def with_address_cues(request, snapshot):
    # Anonymous delivery followed by an explicit call can occur in archived jobs.
    from .storyboard_repair import paced_payload
    paced=paced_payload(request['payload'])
    if paced is not request['payload']:
        request={**request,'payload':paced}
    if request.get('direct_address_policy') or not snapshot:
        return request
    from .source_content import prepare_final_addresses
    payload=dict(request['payload'])
    payload['required_dialogue']=copy.deepcopy(payload.get('required_dialogue',[]))
    prepare_final_addresses(payload,(snapshot.get('draft') or {}).get('analysis_materials'))
    return {**request,'payload':payload, 'direct_address_policy':1}


def parse(engine, j, raw, obj, allow_cast_addition, rebalance_cuts):
    cut_points_materialized = False
    if j['kind']=='storyboard':
        from .storyboard_cut_points import materialize
        from .storyboard_reply_shape import normalize as normalize_shape
        fields=normalize_shape(obj,j['request'])
        if fields:j.setdefault('artifacts',{})['director_reply_shape']=fields
        cut_points_materialized = materialize(obj, j['request']) or bool(fields)
        from .storyboard_wire_ownership import normalize as expand_owned_references
        cut_points_materialized = expand_owned_references(obj,j['request']) or cut_points_materialized
    if j['kind']=='restricted_rewrite':
        from .restricted_rewrite import apply
        episode=next((e for e in j['input_snapshot'].get('episodes',[]) if e.get('id')==j.get('episode_id')),None)
        if not episode:raise ValueError('改写来源集数不存在。')
        prior=(j['input_snapshot'].get('restricted_effective_episodes') or {}).get(j.get('episode_id')) or {}
        base=prior.get('effective_text') if prior.get('source_sha256')==native.digest(episode['text']) else episode['text']
        result=apply(base,j['request'],obj)
        if base!=episode['text']:
            result['previous_effective_sha256']=result['source_sha256'];result['source_sha256']=native.digest(episode['text'])
        return result
    if j['kind']=='storyboard' and j.get('request',{}).get('patch_contract'):
        from .storyboard_repair import CONTRACT, GENERAL_CONTRACT, RANGE_CONTRACT, FULL_DIALOGUE_CONTRACT, SILENT_TAIL_CONTRACT, merge
        j.setdefault('artifacts', {})  # Preserve nested validation/compilation evidence.
        if j['request']['patch_contract']==FULL_DIALOGUE_CONTRACT:
            assembled=json.dumps(obj,ensure_ascii=False,separators=(',',':')) if cut_points_materialized else raw
            j['repair_candidate_raw']=assembled
            from storyboard_v4_wire import _check
            _check(obj,j['request']['response_format']['json_schema']['schema'])
            result=engine._parse_result({**j,'request':j['request']['original_request']},assembled,
                allow_cast_addition=allow_cast_addition,rebalance_cuts=rebalance_cuts)
            j['assembled_raw']=assembled
            return result
        from .storyboard_wire_ownership import FIELD_PATCHES
        if j['request']['patch_contract'] not in (CONTRACT,GENERAL_CONTRACT,RANGE_CONTRACT,SILENT_TAIL_CONTRACT,*FIELD_PATCHES):raise ValueError('未知分镜返修协议。')
        repeats=[]
        timing_addressees=[]
        source_tail=[]
        try:
            candidate=merge(j['request'],raw,audit=repeats,timing_audit=timing_addressees,source_tail_audit=source_tail)
        except ValueError as exc:
            if str(exc)!='分镜返修没有修改。':raise
            # An empty edit may be correct after a local validation fix. Recheck the
            # retained candidate, including all dialogue, reference and timing rules.
            retained=j['request']['candidate_before_patch']
            assembled=json.dumps(retained,ensure_ascii=False,separators=(',',':'))
            try:
                result=engine._parse_result({**j,'request':j['request']['original_request']},assembled,
                    allow_cast_addition=allow_cast_addition,rebalance_cuts=rebalance_cuts)
            except (ValueError,KeyError) as reason:
                raise ValueError('返修未改变分镜，原稿复核仍未通过：'+str(reason)) from reason
            j['assembled_raw']=assembled
            return result
        assembled=json.dumps(candidate,ensure_ascii=False,separators=(',',':'))
        j['repair_candidate_raw']=assembled
        original_job={**j,'request':j['request']['original_request']}
        result=engine._parse_result(original_job,assembled,allow_cast_addition=allow_cast_addition,rebalance_cuts=rebalance_cuts)
        if repeats:j['artifacts']['duplicate_dialogue_fragments_removed']=repeats
        if timing_addressees:j['artifacts']['timing_addressee_restorations']=timing_addressees
        if source_tail:j['artifacts']['dialogue_source_tail_restorations']=source_tail
        j['assembled_raw']=assembled
        return result
    if obj.get('episode_id')!=j['episode_id']:
        raise ValueError(f"episode_id不匹配：实际{obj.get('episode_id')!r}，预期{j['episode_id']}")
    if not isinstance(obj.get('segments'),list):
        raise ValueError('segments缺失或不是数组。')
    if not obj['segments']:
        raise ValueError('segments为空：未返回任何分镜，不能视为整集完成。')
    # Use the native schema and frozen technical references; do not interpret plot or performance.
    schema=j['request'].get('response_format',{}).get('json_schema',{}).get('schema')
    if schema:
        from storyboard_v4_wire import _check
        _check(obj,schema)
    from .storyboard_cast_repair import reconcile, request_with_additions
    artifacts=j.setdefault('artifacts',{})
    applied=artifacts.get('scene_cast_additions') if artifacts.get('scene_cast_additions_applied') else []
    request=request_with_additions(j['request'],applied)
    request=with_address_cues(request,j.get('input_snapshot'))
    from .storyboard_transitions import classify, link
    projected=classify(request['payload'])
    if projected is not request['payload']:
        request={**request,'payload':projected}
        artifacts['flashback_boundaries']=link(obj,projected,apply=True)
    removals,additions=reconcile(obj,request,add_missing=allow_cast_addition)
    if allow_cast_addition:
        from .scene_look_integrity import issues as scene_binding_issues
        from .scene_prop_repair import selected_ids, source_additions as source_prop_additions
        conflicts={(row['scene_id'], row['prop_ref']) for row in scene_binding_issues(obj,request)
                   if 'prop_ref' in row}
        additions += [row for row in source_prop_additions(
                          request, selected_ids=selected_ids(j.get('input_snapshot') or {}))
                      if (row['scene_id'], row['prop_ref']) in conflicts]
    if removals:artifacts['scene_cast_reference_removals']=removals
    if additions:artifacts['scene_cast_additions']=additions
    try:
        engine._reference_check(obj,{**j,'request':request_with_additions(request,additions)},rebalance_cuts=rebalance_cuts)
    except ValueError:
        # Build feedback only on failure, from the decoded shots, never from provider prose.
        if request.get('storyboard_ordered_speech') and not request.get('patch_contract'):
            from .storyboard_retry import record_pacing
            record_pacing(artifacts, obj, request['payload'].get('required_dialogue', ()))
        raise
    return obj


def publish(engine, p, j, result):
    if j['kind']=='restricted_rewrite':
        previous=(p.get('restricted_effective_episodes') or {}).get(j['episode_id'])
        if previous:p.setdefault('restricted_revision_history',[]).append(copy.deepcopy(previous))
        p.setdefault('restricted_effective_episodes',{})[j['episode_id']]={**copy.deepcopy(result),
            'source_job_id':j.get('restriction_source_job_id'),'revision_job_id':j['id']}
        source=engine.store.state['jobs'].get(j.get('restriction_source_job_id'),{})
        if source.get('kind')=='video_prompts' and j['episode_id'] in p.get('storyboards',{}):
            p['storyboards'][j['episode_id']]['input_stale']=True
    else:
        p.setdefault('storyboard_compatible_versions',{}).pop(j['episode_id'],None)
        previous=p['storyboards'].get(j['episode_id'],{})
        if j.get('dialogue_supplement_rerun'):
            p.setdefault('dialogue_supplements', {})[j['episode_id']] = j['dialogue_supplement_rerun']
        p['storyboards'][j['episode_id']]={'raw':j.get('assembled_raw',j['raw']),'technical':result,
            'style_snapshot':visual_style.snapshot(j.get('input_snapshot',p)),
            'summary':{'segments':len(result['segments']),'seconds':10*len(result['segments']),'job_id':j['id']},
            **({'source_actions_by_shot':copy.deepcopy(j['artifacts']['source_actions_by_shot'])}
               if (j.get('artifacts') or {}).get('source_actions_by_shot') else {}),
            'quality_status':'technical_format_passed_no_semantic_audit','confirmed_version':p['draft']['confirmed_version']}
        if j.get('request',{}).get('scene_timeline_policy'):
            p['storyboards'][j['episode_id']]['scene_timeline_policy']=j['request']['scene_timeline_policy']
        source_snapshot=j.get('input_snapshot') or {}
        if source_snapshot.get('_new_storyboard_policy_episode')==j['episode_id']:
            p['storyboards'][j['episode_id']]['source_visual_label_policy']=source_snapshot.get('_new_storyboard_policy_version','R52_SOURCE_VISUAL_LABEL_V1')
        elif (j['kind'] in ('storyboard_edit','storyboard_recovery') or j.get('dialogue_supplement_rerun')) and 'source_visual_label_policy' in previous:
            p['storyboards'][j['episode_id']]['source_visual_label_policy']=previous['source_visual_label_policy']
        if source_snapshot.get('_storyboard_source_projection_episode') == j['episode_id']:
            p['storyboards'][j['episode_id']]['source_projection_policy'] = source_snapshot['_storyboard_source_projection']
        elif (j['kind'] in ('storyboard_edit', 'storyboard_recovery') or j.get('dialogue_supplement_rerun')) and 'source_projection_policy' in previous:
            p['storyboards'][j['episode_id']]['source_projection_policy'] = previous['source_projection_policy']
        language_sha = source_snapshot.get('_storyboard_language_sha256')
        if not language_sha and j['kind'] in ('storyboard_edit','storyboard_recovery'):
            language_sha = previous.get('source_dialogue_translation_sha256')
        if language_sha:
            p['storyboards'][j['episode_id']]['source_dialogue_translation_sha256'] = language_sha
        from .storyboard_expansion import PLAN_CONTRACT
        source=j if j['kind']=='storyboard' else engine.store.state['jobs'].get(j.get('source_job_id'),{})
        if source.get('request',{}).get('plan_contract')==PLAN_CONTRACT:
            p['storyboards'][j['episode_id']]['contract']=PLAN_CONTRACT
            source_request=source.get('request') or {}
            if (source_request.get('reference_budget_policy')
                    or (source_request.get('original_request') or {}).get('reference_budget_policy')
                    or previous.get('reference_budget_policy')):
                from .video_reference_binding import BUDGET_POLICY
                p['storyboards'][j['episode_id']]['reference_budget_policy']=BUDGET_POLICY
            if j['kind'] in ('storyboard_edit','storyboard_recovery') and previous.get('contract')==PLAN_CONTRACT:
                p['storyboards'][j['episode_id']]['prompt_expansion']=copy.deepcopy(previous.get('prompt_expansion',{}))
