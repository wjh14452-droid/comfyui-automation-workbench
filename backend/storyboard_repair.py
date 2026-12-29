"""Bounded one-segment protocol repair for an existing whole-episode receipt."""
import copy
import json
import math
import re
from .response_json import decode_response, _consistent_pairs
from .storyboard_wire_ownership import CAST_PATCH, FIELD_PATCHES, PROP_PATCH, enabled as owned_wire, mark as mark_wire, normalize as expand_owned
from .directing_rules import SPATIAL_PLANNING, NATURAL_TURN_PLANNING
from .storyboard_source_bindings import INSTRUCTION as ACTOR_INSTRUCTION, MARKER as ACTOR_CONTRACT, issues as actor_issues
from .text_rules import STORYBOARD_RULES
from .video_constraints import MUSIC, OVERLAYS

CONTRACT='R52_STORYBOARD_SEGMENT_REPAIR_V1'
GENERAL_CONTRACT='R52_STORYBOARD_PATCH_REPAIR_V1'
RANGE_CONTRACT='R52_STORYBOARD_RANGE_REPAIR_V1'
FULL_DIALOGUE_CONTRACT='R52_STORYBOARD_FULL_DIALOGUE_REPAIR_V1'
SILENT_TAIL_CONTRACT='R52_STORYBOARD_SILENT_TAIL_REPAIR_V1'

_LEGACY_ACTOR_INSTRUCTION = re.compile(
    r'^' + re.escape(ACTOR_CONTRACT)
    + r': Each shot has its own visible_characters list\.[^\n]*?'
      r'(?:Return one complete root JSON and stop after closing it\.|Follow the current response schema once; repair requests use their specified repair envelope\.)',
    re.MULTILINE,
)


def retained_candidate(job):
    """Return the whole-episode request and latest reconstructable repair candidate."""
    request = job.get('request', {})
    from .storyboard_cast_repair import request_with_additions
    artifacts=job.get('artifacts') or {}
    additions=artifacts.get('scene_cast_additions') if artifacts.get('scene_cast_additions_applied') else []
    raw = job.get('raw', '')
    contract = request.get('patch_contract')
    if not contract:
        return request_with_additions(request,additions), raw
    original = request_with_additions(request['original_request'],additions)
    saved = job.get('repair_candidate_raw')
    if contract == FULL_DIALOGUE_CONTRACT:
        from storyboard_v4_wire import _check
        options = []
        before = json.dumps(request.get('candidate_before_patch', {}), ensure_ascii=False)
        for candidate_raw in dict.fromkeys((saved, raw, before)):
            if not candidate_raw:
                continue
            try:
                candidate, _ = decode_response(candidate_raw)
                from .storyboard_cut_points import materialize
                changed = materialize(candidate, request)
                changed = expand_owned(candidate,request) or changed
                _check(candidate, original['response_format']['json_schema']['schema'])
            except (ValueError, KeyError, TypeError):
                continue
            serialized = json.dumps(candidate, ensure_ascii=False, separators=(',', ':')) if changed else candidate_raw
            options.append((_retained_coverage(candidate, original['payload']), serialized))
        if options:
            return original, max(options, key=lambda row: row[0])[1]
    elif saved:
        if contract != RANGE_CONTRACT:
            return original, saved
        # Older receipts could retain a range that erased an existing action.
        # Replay the original reply if that snapshot lost an episode anchor.
        before=request['candidate_before_patch']['segments']
        try:
            saved_obj,_=decode_response(saved)
            if _action_sources(before,original['payload']) <= _action_sources(saved_obj['segments'],original['payload']):
                return original, saved
        except (ValueError,KeyError,TypeError):
            pass
    if contract in (CONTRACT, GENERAL_CONTRACT, RANGE_CONTRACT, SILENT_TAIL_CONTRACT, *FIELD_PATCHES):
        try:
            candidate = merge(request, raw)
        except (ValueError, KeyError, TypeError, IndexError):
            candidate = (_retain_locked_cut_candidate(request, raw)
                         or _retain_valid_timing_groups(request, raw)
                         or _retain_progressing_range(request, raw, original)
                         or _retain_independent_dialogue_window(request, raw, original)
                         or _retain_anchored_timing_windows(request, raw, original))
        if candidate is not None:
            return original, json.dumps(candidate, ensure_ascii=False, separators=(',', ':'))
    fallback=copy.deepcopy(request.get('candidate_before_patch', {}))
    if request.get('append_only'):
        fallback['segments'].pop()
    return original, json.dumps(fallback, ensure_ascii=False)


def _retain_progressing_range(request, raw, original):
    """Keep a strict, source-ordered improvement as private continuation state."""
    if request.get('patch_contract') != RANGE_CONTRACT:
        return None
    from storyboard_v4_wire import _check
    from .storyboard_cut_points import materialize, ORDERED_SPEECH
    from .dialogue_boundaries import issues as boundary_issues
    from .scene_reference_integrity import inherit_scene_time
    from .scene_look_integrity import resolve_locked_looks
    from .shot_identity import compile_plan
    try:
        obj,_ = decode_response(raw)
        materialize(obj, request)
        expand_owned(obj, request)
        _check(obj, request['response_format']['json_schema']['schema'])
        before = request['candidate_before_patch']
        start,end = request['range_start_index'], request['range_end_index']
        rows = before['segments']
        new_rows = obj['replacement']
        if not 0 <= start < end <= len(rows) or not new_rows or (start == 0 and end == len(rows)):
            return None
        payload=original['payload']
        turns=payload.get('required_dialogue',[])
        expected=expected_range_dialogue_parts(before, turns, start, end)
        if expected is None or expected != request['range_expected_parts']:
            return None
        required={part['turn_ref']:(part['part_start'],part['part_end'],i)
                  for i,part in enumerate(expected)}
        actual=_canonical_dialogue_parts(new_rows)
        cursor=(-1,0)
        for ref,a,b in actual:
            lo,hi,rank=required[ref]
            if not lo <= a < b <= hi or (rank,a) < cursor:
                return None
            cursor=(rank,b)
        if request.get('lock_timing_delivery'):
            _restore_timing_addressees(rows[start:end],new_rows)
            if (_canonical_dialogue_parts(rows[start:end],lock_delivery=True)
                    != _canonical_dialogue_parts(new_rows,lock_delivery=True)):
                return None
        result={**before,'segments':rows[:start]+new_rows+rows[end:]}
        # Keep all actions already anchored to this range. New anchors have to
        # belong to the issued source context, not a different part of the episode.
        action_ids={u['paragraph_id'] for u in payload.get('source_units',[]) if u.get('kind')=='action'}
        local_ids={u['paragraph_id'] for u in request['payload'].get('source_units',[])}
        def sources(items):
            return {p for item in items for shot in item['segment']['shots']
                    for p in shot.get('source_paragraph_ids',[])}
        prior_sources=sources(rows[start:end])
        if not (prior_sources & action_ids) <= sources(new_rows) <= (local_ids | prior_sources):
            return None
        def diagnostics(obj):
            diagnostic=copy.deepcopy(obj)
            inherit_scene_time(diagnostic,original)
            resolve_locked_looks(diagnostic,original)
            identity=[]
            compile_plan(diagnostic,original,issues=identity)
            hard=identity+dialogue_identity_issues(diagnostic,payload)+actor_issues(diagnostic,original)
            hard += [i for i in independent_reference_issues(diagnostic,original)
                     if i['code'] != 'MISSING_ACTION_ANCHOR']
            hard += shot_timing_issues(diagnostic)
            soft=(len(boundary_issues(diagnostic,payload)),
                  len(dialogue_timing_issues(diagnostic,turns,ordered_speech=original.get(ORDERED_SPEECH,False))))
            return hard,soft
        old_hard,old_soft=diagnostics({'segments':rows[start:end]})
        hard,soft=diagnostics({'segments':new_rows})
        if hard or any(new > old for new,old in zip(soft,old_soft)):
            return None
        old_issues=dialogue_issues(before,turns)
        new_issues=dialogue_issues(result,turns)
        def defect_score(issues):
            misses=next((i['missing_ranges'] for i in issues if i['code']=='DIALOGUE_INCOMPLETE'),[])
            return (sum(p['part_end']-p['part_start'] for p in misses),
                    sum(i['code']!='DIALOGUE_INCOMPLETE' for i in issues))
        old_score=defect_score(old_issues)
        score=defect_score(new_issues)
        if score[0] > old_score[0] or score[1] > old_score[1] or score>=old_score:
            return None
        return result
    except (ValueError, KeyError, TypeError, IndexError):
        return None


def _retain_independent_dialogue_window(request, raw, original):
    """Salvage an exact independent window even if a wider reply is defective."""
    if request.get('patch_contract') != RANGE_CONTRACT or request.get('append_only'):
        return None
    from storyboard_v4_wire import _check
    from .storyboard_cut_points import materialize
    try:
        obj,_=decode_response(raw)
        materialize(obj,request)
        expand_owned(obj,request)
        _check(obj,request['response_format']['json_schema']['schema'])
        rows=obj['replacement']
        if len(rows)>64:
            return None
        base=request['candidate_before_patch']
        payload=original['payload']
        turns=payload.get('required_dialogue',[])
        speech=dialogue_issues(base,turns)+dialogue_identity_issues(base,payload)
        scope=_localized_dialogue_range(base,turns,speech,payload.get('source_units',[]))
        if not scope:
            return None
        start,end,expected=scope
        lower,upper=request['range_start_index'],request['range_end_index']
        if not lower<=start<end<=upper or (start,end)==(lower,upper):
            return None
        sub=build_range(original,base,start,end,expected,speech)
        target=[(p['turn_ref'],p['part_start'],p['part_end']) for p in expected]
        if not target:
            return None
        # Select by immutable source spans, not by a model-returned segment ID.
        # If multiple windows match, decline unless one is unambiguously
        # valid under the same action, speaker, reference and pacing checks.
        proven=[]
        for left in range(len(rows)):
            for right in range(left+1,len(rows)+1):
                span=rows[left:right]
                if _canonical_dialogue_parts(span)!=target:
                    continue
                encoded=json.dumps({'replacement':span},ensure_ascii=False,separators=(',',':'))
                isolated=_retain_progressing_range(sub,encoded,original)
                if isolated is not None:
                    proven.append(isolated)
                    if len(proven)>1:
                        return None
        return proven[0] if proven else None
    except (ValueError,TypeError,KeyError,IndexError):
        return None


def _retain_anchored_timing_windows(request, raw, original):
    """Recover uniquely matched timing groups while discarding extra returned segments."""
    if request.get('patch_contract') != GENERAL_CONTRACT or not request.get('timing_patch_indices'):
        return None
    from storyboard_v4_wire import _check
    from .storyboard_cut_points import materialize,ORDERED_SPEECH
    from .scene_reference_integrity import inherit_scene_time
    from .scene_look_integrity import resolve_locked_looks
    from .shot_identity import compile_plan
    from .dialogue_boundaries import issues as boundary_issues
    try:
        obj,_=decode_response(raw)
        materialize(obj,request)
        expand_owned(obj,request)
        _check(obj,request['response_format']['json_schema']['schema'])
        candidate=request['candidate_before_patch']
        rows=candidate['segments']
        payload=original['payload']
        turns=payload.get('required_dialogue',[])
        authorized=set(request['timing_patch_indices'])
        all_actions={u['paragraph_id'] for u in payload.get('source_units',[]) if u.get('kind')=='action'}
        ranges=[]
        for index in sorted(authorized):
            if ranges and ranges[-1][1]==index:
                ranges[-1][1]+=1
            else:
                ranges.append([index,index+1])
        valid=[]
        def anchors(items):
            return {p for row in items for shot in row['segment']['shots'] for p in shot.get('source_paragraph_ids',[])}
        for start,end in ranges:
            touching=[op for op in obj['operations'] if op['start_index']<end and start<op['start_index']+op['delete_count']]
            if len(touching)!=1 or touching[0]['start_index']!=start or touching[0]['delete_count']!=end-start:
                continue
            before=rows[start:end]
            possible=touching[0]['replacement']
            if not possible or len(possible)>64:
                continue
            required=_canonical_dialogue_parts(before)
            before_actions=anchors(before)&all_actions
            matches=[]
            for left in range(len(possible)):
                for right in range(left+1,len(possible)+1):
                    part=possible[left:right]
                    if _canonical_dialogue_parts(part)!=required or (anchors(part)&all_actions)!=before_actions:
                        continue
                    checked=copy.deepcopy(part)
                    _restore_timing_addressees(before,checked)
                    if _canonical_dialogue_parts(before,lock_delivery=True)!=_canonical_dialogue_parts(checked,lock_delivery=True):
                        continue
                    view={'segments':copy.deepcopy(checked)}
                    inherit_scene_time(view,original)
                    resolve_locked_looks(view,original)
                    identity=[]
                    compile_plan(view,original,issues=identity)
                    if identity or actor_issues(view,original) or dialogue_identity_issues(view,payload) or boundary_issues(view,payload):
                        continue
                    if any(i['code']!='MISSING_ACTION_ANCHOR' for i in independent_reference_issues(view,original)):
                        continue
                    if shot_timing_issues(view) or dialogue_timing_issues(view,turns,ordered_speech=original.get(ORDERED_SPEECH,False)):
                        continue
                    matches.append(checked)
            if len(matches)==1 and matches[0]!=before:
                valid.append((start,end,matches[0]))
        if valid:
            result=copy.deepcopy(candidate)
            for start,end,part in reversed(valid):
                result['segments'][start:end]=part
            return result
    except (ValueError,TypeError,KeyError,IndexError):
        pass
    return None


def local_dialogue_completion(original, candidate):
    """Extend only an existing same-turn continuation; do not invent a shot."""
    turns=original['payload'].get('required_dialogue',[])
    diagnostics=dialogue_issues(candidate,turns)
    missing=next((row['missing_ranges'] for row in diagnostics
                  if row['code']=='DIALOGUE_INCOMPLETE'),[])
    if not missing or len(missing)>4 or any(row.get('code') not in
            ('DIALOGUE_INCOMPLETE','DIALOGUE_COVERAGE_OR_ORDER') or row.get('duplicate_ranges')
            for row in diagnostics):
        return None
    changed=copy.deepcopy(candidate)
    lines=[line for item in changed.get('segments',[]) for shot in item['segment']['shots']
           for line in shot.get('dialogue',[])]
    applied=[]
    for gap in missing:
        ref,lo,hi=gap['turn_ref'],gap['part_start'],gap['part_end']
        matching=[(i,line) for i,line in enumerate(lines) if line['turn_ref']==ref]
        # The interval must already have a real delivery. Use its existing
        # predecessor if it is the same turn; no line creation or voice change.
        before=[(i,line) for i,line in matching if line['part_end']==lo]
        after=[(i,line) for i,line in matching if line['part_start']==hi]
        if len(before)==1 and not after and before[0][0]==matching[-1][0]:
            _,line=before[0]
            line['part_end']=hi
        elif len(after)==1 and not before and after[0][0]==matching[0][0]:
            _,line=after[0]
            line['part_start']=lo
        else:
            return None
        applied.append({**gap})
    if dialogue_issues(changed,turns):
        return None
    from .dialogue_boundaries import issues as boundary_issues
    if boundary_issues(changed,original['payload']):
        return None
    return changed,applied


def bounded_repair(request):
    """Fail closed: this contract may not pay to rewrite the whole episode."""
    contract=request.get('patch_contract')
    rows=(request.get('candidate_before_patch') or {}).get('segments') or []
    if contract == CAST_PATCH:
        return bool(request.get('cast_field_scope'))
    if contract == PROP_PATCH:
        return bool(request.get('prop_field_scope'))
    if contract == CONTRACT:
        return len(rows)>1 and 0<=request.get('patch_index',-1)<len(rows)
    if contract == SILENT_TAIL_CONTRACT:
        return bool(rows)
    if contract == RANGE_CONTRACT:
        start,end=request.get('range_start_index',-1),request.get('range_end_index',-1)
        return 0<=start<end<=len(rows) and end-start<len(rows)
    if contract == GENERAL_CONTRACT:
        groups=request.get('timing_group_scope') or []
        indices={i for start,end in groups for i in range(start,end)}
        if not indices:
            indices=set(request.get('affected_patch_indices') or request.get('timing_patch_indices') or ())
        return bool(indices) and indices < set(range(len(rows)))
    return False


def _retain_valid_timing_groups(request, raw):
    # A rejected repair may still contain independent groups that fix their
    # bounded problems. Recover into the next candidate only; never publish it.
    groups = request.get('timing_group_scope')
    if not groups:
        return None
    try:
        result, _ = decode_response(raw)
    except (ValueError, TypeError):
        return None
    from .storyboard_wire_ownership import expand_group_operations
    from .storyboard_locked_pacing import KEY as LOCKED_PACING, enabled as locked_pacing, expand as expand_locked_pacing
    if isinstance(result,dict):
        if locked_pacing(request):expand_locked_pacing(result,request,strict=False)
        else:expand_group_operations(result,request,strict=False)
    operations = result.get('operations') if isinstance(result, dict) else None
    if not isinstance(operations, list):
        return None
    original = request['original_request']
    candidate = request['candidate_before_patch']
    turns = original['payload'].get('required_dialogue', [])
    valid = []
    from .dialogue_boundaries import issues as boundary_issues
    from .scene_reference_integrity import inherit_scene_time
    actions = {u['paragraph_id'] for u in original['payload'].get('source_units', [])
               if u.get('kind') == 'action'}
    assigned = {(g['start_index'],g['start_index']+g['replace_count']):
                {issue['paragraph_id'] for issue in g['issues'] if issue.get('code')=='MISSING_ACTION_ANCHOR'}
                for g in request['payload'].get('timing_repair_groups', [])}
    def references(rows):
        return {pid for item in rows for shot in item['segment']['shots']
                for pid in shot.get('source_paragraph_ids', [])}
    for start, end in groups:
        touching = [op for op in operations if isinstance(op, dict)
                    and type(op.get('start_index')) is int and type(op.get('delete_count')) is int
                    and ((start <= op['start_index'] < end) or
                         (op['start_index'] < start < op['start_index'] + op['delete_count']))]
        if len(touching) != 1:
            continue
        op, = touching
        if (op['start_index'], op['delete_count']) != (start, end - start):
            continue
        single = {**request, 'timing_group_scope': [[start,end]],
                  'response_format':copy.deepcopy(request['response_format'])}
        single.pop(LOCKED_PACING,None) # the isolated operation was already decoded from the frozen ledger
        single['response_format']['json_schema']['schema']['properties']['operations'].update(minItems=1,maxItems=1)
        try:
            checked = merge(single, json.dumps({'root_fields':result.get('root_fields'),
                                                'operations':[op]}, ensure_ascii=False))
            count = len(checked['segments']) - len(candidate['segments']) + end - start
            repaired = checked['segments'][start:start + count]
            view = {'segments':repaired}
            inherit_scene_time(view, original)
            # The whole-episode publication path already safely rebalances
            # cuts. Use that same rule before retaining a successful group.
            rebalance_dialogue_cuts(view,turns)
            required = (references(candidate['segments'][start:end]) & actions) | assigned.get((start,end),set())
            if (not required <= references(repaired)
                    or dialogue_timing_issues(view, turns, ordered_speech=True)
                    or boundary_issues(view, original['payload'])
                    or any(issue['code'] != 'MISSING_ACTION_ANCHOR'
                           or issue.get('paragraph_id') in required
                           for issue in independent_reference_issues(view, original))):
                continue
        except (ValueError, KeyError, TypeError, IndexError):
            continue
        valid.append((start,end,repaired))
    if not valid:
        return None
    retained = copy.deepcopy(candidate)
    for start,end,repaired in reversed(valid):
        retained['segments'][start:end] = repaired
    return retained


def _retained_coverage(candidate, payload):
    """Prefer the strongest source coverage, even when the latest JSON is valid."""
    from .dialogue_continuation import ledger
    turns = payload.get('required_dialogue', [])
    rows = ledger(candidate, turns)
    speech = sum(row['required_range'][1] - sum(b-a for a,b in row['missing_ranges']) for row in rows)
    issued = {row['paragraph_id'] for row in payload.get('source_units', []) if row.get('kind') == 'action'}
    actions = {paragraph for item in candidate['segments'] if isinstance(item, dict)
               for shot in item.get('segment', item).get('shots', [])
               for paragraph in shot.get('source_paragraph_ids', [])}
    return speech, len(actions & issued), -sum(not row['complete'] for row in rows)


def rebase_candidate(original, raw, current, *, with_truncation=False):
    """The receipt supplies plans, while the current request owns source and rules."""
    from collections import defaultdict
    from .storyboard_cut_points import materialize
    truncated=False
    try:
        candidate, _ = decode_response(raw)
    except json.JSONDecodeError:
        candidate = retained_prefix(raw)
        truncated=True
    from .storyboard_reply_shape import normalize as normalize_shape
    normalize_shape(candidate,original)
    materialize(candidate, original, strict=False)
    expand_owned(candidate, original, strict=False)

    def turn_index(request):
        rows = defaultdict(list)
        for turn in request['payload'].get('required_dialogue', []):
            key = tuple(turn.get(name) for name in ('source_paragraph_id', 'speaker_ref', 'voice_mode', 'text'))
            rows[key].append(turn['turn_ref'])
        return rows

    new = turn_index(current)
    refs = {}
    for key, old_refs in turn_index(original).items():
        new_refs = new.get(key, [])
        if len(old_refs) == len(new_refs) == 1:
            refs[old_refs[0]] = new_refs[0]
    for item in candidate.get('segments', []):
        segment = item.get('segment', item)
        for shot in segment.get('shots', []):
            for line in shot.get('dialogue', []):
                if line.get('turn_ref') in refs:
                    line['turn_ref'] = refs[line['turn_ref']]
                line.pop('start', None)
                line.pop('end', None)
    serialized=json.dumps(candidate, ensure_ascii=False, separators=(',', ':'))
    return (serialized,truncated) if with_truncation else serialized


def _scoped_directing_rules(original_request):
    """Carry forward planning constraints without adding a whole-episode envelope."""
    system = original_request.get('system', '')
    rules = (
        ' 按原稿因果和既定动作链保留动作、对白及反应。按原对白顺序保留每个turn_ref和连续的原文字符范围；'
        '使用whole_part或已提供的safe_split_offsets，在完整词句边界拆分。保留说话人、原音类及已确定的受话人，'
        '说话方式只能使用该原对白允许的取值。画外及内心声音不变成可见人物对口型；普通对白不能改为仅画面。'
        '为自然动作、清晰语速和反应留出时间，优先利用当前范围内的镜头和允许的追加片段。'
        '情绪和语境决定语速、音量与停顿，不统一拖慢或刻意加重语气；先保留必要对白和动作，余量优先用于段尾自然反应或动作收尾，不强制静音尾巴。'
        '当前返修范围之外的正确内容原样保留。'
    )
    from .storyboard_prompt_contract import SEGMENT_CLOCK, current_framing_rules
    rules += NATURAL_TURN_PLANNING + '\n' + SEGMENT_CLOCK
    from . import storyboard_cut_points
    if original_request.get(storyboard_cut_points.INLINE_CUTS):
        rules += '\n' + storyboard_cut_points.INLINE_INSTRUCTION
    elif original_request.get(storyboard_cut_points.ORDERED_SPEECH):
        rules += '\n' + storyboard_cut_points.INSTRUCTION
    elif original_request.get(storyboard_cut_points.KEY):
        rules += '\n' + storyboard_cut_points.TIMED_INSTRUCTION
    if original_request.get('plan_contract') or 'SPATIAL_CONTINUITY_PLAN_V1:' in system:
        rules += SPATIAL_PLANNING
    from .shot_identity import POLICY, INSTRUCTION as IDENTITY_INSTRUCTION
    if original_request.get('payload', {}).get('shot_identity_policy') == POLICY:
        rules += IDENTITY_INSTRUCTION + '\n'
    elif ACTOR_CONTRACT in system:
        rules += ACTOR_INSTRUCTION
    if original_request.get('payload', {}).get('issued_scene_evidence'):
        from .scene_reference_integrity import _INSTRUCTION as scene_instruction
        rules += scene_instruction
    from . import cinematic_direction as cinema
    if cinema.enabled(original_request):
        rules += '\n仅对允许修改的画面执行导演复核，纯时长修正不得重新调度。\n' + cinema.BRIEF
    return current_framing_rules(rules)


def retained_prefix(raw):
    """Recover only complete leading JSON segments from an explicitly cut response."""
    value=raw.strip().lstrip('\ufeff').lstrip()
    if value.startswith('```'):
        value='\n'.join(value.splitlines()[1:])
    decoder=json.JSONDecoder(object_pairs_hook=_consistent_pairs);n=len(value);i=0;out={}
    def whitespace(pos):
        while pos<n and value[pos].isspace():pos+=1
        return pos
    def truncated(exc):return exc.pos>=n-2 or exc.msg.startswith('Unterminated string')
    i=whitespace(i)
    if i>=n or value[i]!='{':raise ValueError('分镜回执缺少对象开头。')
    i+=1
    while True:
        i=whitespace(i)
        if i>=n:break
        if value[i]==',':i=whitespace(i+1)
        if i>=n or value[i]=='}':break
        try:key,i=decoder.raw_decode(value,i)
        except json.JSONDecodeError as exc:
            if truncated(exc):break
            raise
        if not isinstance(key,str) or key in out:raise ValueError('分镜回执字段重复或无效。')
        i=whitespace(i)
        if i>=n or value[i]!=':':raise ValueError('分镜回执字段缺少冒号。')
        i=whitespace(i+1)
        if key=='segments' and i<n and value[i]=='[':
            rows=[];out[key]=rows;i+=1
            while True:
                i=whitespace(i)
                if i>=n:break
                if value[i]==']':i+=1;break
                if value[i]==',':i=whitespace(i+1)
                try:item,i=decoder.raw_decode(value,i)
                except json.JSONDecodeError as exc:
                    if truncated(exc) and rows:return out
                    raise
                if not isinstance(item,dict):raise ValueError('分镜片段不是对象。')
                rows.append(item)
            if i>=n:break
        else:
            try:out[key],i=decoder.raw_decode(value,i)
            except json.JSONDecodeError as exc:
                if truncated(exc):break
                raise
    if not out.get('segments'):raise ValueError('没有可复用的完整分镜片段。')
    return out


def build_general(original_request, candidate, error, timing_indices=None, issues=None, *, affected_indices=None):
    """Ask for bounded edits when the technical failure has no unique segment."""
    schema=original_request['response_format']['json_schema']['schema']
    segments=candidate.get('segments') if isinstance(candidate,dict) else None
    if not isinstance(segments,list):raise ValueError('没有可复用的分镜片段。')
    item_schema=copy.deepcopy(schema['properties']['segments']['items'])
    fields={k:copy.deepcopy(v) for k,v in schema['properties'].items() if k!='segments'}
    required=[k for k in schema['required'] if k!='segments']
    op={'type':'object','properties':{'start_index':{'type':'integer','minimum':0,'maximum':len(segments)},
        'delete_count':{'type':'integer','minimum':0,'maximum':len(segments)},
        'replacement':{'type':'array','items':item_schema}},
        'required':['start_index','delete_count','replacement'],'additionalProperties':False}
    output={'type':'object','properties':{'root_fields':{'type':'object','properties':fields,'required':required,'additionalProperties':False},
        'operations':{'type':'array','items':op,'minItems':0,'maxItems':max(1,len(segments)+1)}},
        'required':['root_fields','operations'],'additionalProperties':False}
    payload=copy.deepcopy(original_request['payload'])
    payload.update(task='storyboard_patch_repair',candidate=copy.deepcopy(candidate),technical_error=str(error))
    if issues:payload['technical_issues']=copy.deepcopy(issues)
    if timing_indices:
        payload['timing_error_segment_indices']=timing_indices
        payload['locked_dialogue_parts_by_segment']=[{'segment_index':index,
            'parts':[{'turn_ref':line.get('turn_ref'),'part_start':line.get('part_start'),'part_end':line.get('part_end')}
                     for shot in segments[index].get('segment',{}).get('shots',[]) for line in shot.get('dialogue',[])]}
            for index in timing_indices]
    system=('原整集分镜有无法唯一定位的技术错误。结合原稿和完整候选，识别受影响的最小连续片段，'
        '用operations提出插入、替换或删除；start_index从0开始，delete_count是原数组中替换的片段数，'
        '各操作不得重叠，其他片段原样保留。只修复技术遗漏或重复，保留原剧情、对白原文顺序、身份和站位；'
        '需要更多时间时可增加10秒片段，不得删改对白，不编造资产编号。root_fields保留或修复原对象的非片段字段。'
        +STORYBOARD_RULES+' '+MUSIC+' '+OVERLAYS+_scoped_directing_rules(original_request)+' 仅返回规定JSON。')
    if issues:
        system+=' 根据technical_issues中的segment_index和shot_index（均从0开始）逐项处理已定位的问题。按missing_ranges补全原对白字符，保留原说话人。每个片段固定10秒，有声对白依原稿顺序接续；空间不足可增加十秒片段。提交前核对全部问题，保留未受影响片段。'
    if timing_indices:
        system+=' 仅调整timing_error_segment_indices标出的片段，连续受影响片段可作为一个范围替换；如时长不够可拆为更多十秒片段。locked_dialogue_parts_by_segment是该范围原有对白完整有序范围，可拆分但不可漏、重复或改字；不得挪用其他片段对白。不要更改其他片段或根字段。'
    result={'system':system,'payload':payload,'response_format':{'type':'json_schema','json_schema':{'name':'storyboard_patch_repair','strict':True,'schema':output}},
        'patch_contract':GENERAL_CONTRACT,'candidate_before_patch':copy.deepcopy(candidate),'original_request':copy.deepcopy(original_request)}
    if timing_indices:
        result['timing_patch_indices']=timing_indices
        result['timing_patch_policy']='contiguous_range_v2'
        output['properties']['operations']['minItems']=1
        op['properties']['start_index']={'type':'integer','enum':timing_indices}
        op['properties']['delete_count']['minimum']=1
        op['properties']['replacement']['minItems']=1
        # A segment already over ten seconds cannot be solved by moving just
        # the current cut. Surface this directly in the bounded repair input.
        crowded={issue['segment_index'] for issue in issues or [] if issue.get('code')=='COMPRESSED_DIALOGUE'}
        by_turn={t['turn_ref']:t for t in original_request['payload'].get('required_dialogue',[])}
        overflows=[]
        for index in timing_indices:
            if index not in crowded:
                continue
            lines=[line for shot in segments[index]['segment']['shots'] for line in shot.get('dialogue',[])]
            _,_,seconds=_ordered_speech_estimate(lines,by_turn)
            if seconds>10:
                overflows.append({'segment_index':index,'minimum_audible_seconds':round(seconds,2)})
        if overflows:
            payload['segments_needing_more_than_ten_seconds']=overflows
            result['system']+=(' segments_needing_more_than_ten_seconds列出的片段仅对白就超过整段十秒。'
                              '优先在完整句或自然意群处拆成更多十秒段；不能只挪切点，也不能返回空操作。')
    if affected_indices:
        result['affected_patch_indices']=affected_indices
        payload['affected_segment_indices']=affected_indices
        op['properties']['start_index']={'type':'integer','enum':affected_indices}
        result['system']+=(' 只替换affected_segment_indices内的片段；一次覆盖明确的问题。'
                          '可将受影响的连续片段拆成更多十秒段。不得重复、改写或调动其余片段的动作和对白。'
                          '保持root_fields原值。')
    return result


def build_prop_fields(original,candidate,issues):
    """Only write image-reference arrays; shot contents never leave as editable output."""
    fields={};scope={}; items=[]
    units={u['paragraph_id']:u for u in original['payload'].get('source_units',[])}
    for issue in issues:
        si,hi=issue['segment_index'],issue['shot_index']
        key=f'SEG{si+1:04d}_SHOT{hi+1:02d}'
        if key in scope:continue
        shot=candidate['segments'][si]['segment']['shots'][hi]
        allowed=issue['locked_prop_refs']
        field={'type':'array','items':{'type':'string'},'uniqueItems':True,'maxItems':len(allowed)}
        if allowed:field['items']['enum']=allowed
        fields[key]=field
        scope[key]=[si,hi]
        items.append({'shot':key,'scene_id':issue['scene_id'],'allowed_prop_refs':allowed,
                      'old_prop_refs':shot['prop_refs'],'visual_action':shot.get('description'),
                      'source_evidence':[units[pid] for pid in shot.get('source_paragraph_ids',[]) if pid in units]})
    inner={'type':'object','properties':fields,'required':list(fields),'additionalProperties':False}
    schema={'type':'object','properties':{'shot_prop_refs':inner},'required':['shot_prop_refs'],'additionalProperties':False}
    return {'system':('只修shot_prop_refs中指定镜头的道具参考编号。按当镜动作及本场allowed_prop_refs选择确实需要的图，'
                      '无合适编号则返回[]。不能借其他场的图。不要返回分镜、演员、时间、对白或其他字段。'),
            'payload':{'task':'shot_prop_field_repair','patch_items':items},
            'response_format':{'type':'json_schema','json_schema':{'name':'storyboard_prop_field_repair','strict':True,'schema':schema}},
            'patch_contract':PROP_PATCH,'candidate_before_patch':copy.deepcopy(candidate),
            'original_request':copy.deepcopy(original),'prop_field_scope':scope}


def build_cast_fields(original, candidate, issues):
    """Allow only visibility and the corresponding action-owner notation to change."""
    from .shot_identity import authoring_text, source_visual_groups
    from .shot_role_contract import ROLE_RULE
    from .dialogue_binding import turn_owner
    from .shot_form_contract import RULE as FORM_RULE
    from .storyboard_scene_scope import choose_scope, scopes

    payload = original['payload']
    permits = scopes(original)
    units = {u['paragraph_id']: u for u in payload.get('source_units', [])}
    roster = {p['person_ref']: p.get('name') for p in payload.get('person_roster', [])}
    directory = {b['binding_ref']: b['person_ref'] for b in payload.get('visual_binding_directory', [])}
    groups = source_visual_groups(payload)
    turns = {t['turn_ref']: t for t in payload.get('required_dialogue',[]) if t.get('turn_ref')}
    fields = {}
    scope = {}
    items = {}
    for issue in issues:
        si, hi = issue['segment_index'], issue['shot_index']
        key = f'SEG{si+1:04d}_SHOT{hi+1:02d}'
        if key in items:
            items[key]['issues'].append(issue['detail'])
            continue
        shot = candidate['segments'][si]['segment']['shots'][hi]
        permit = choose_scope(shot, permits)
        if not permit:
            return None
        allowed = permit['binding_refs']
        refs = {'type': 'array', 'items': {'type': 'string'}, 'uniqueItems': True, 'maxItems': len(allowed)}
        if allowed:
            refs['items']['enum'] = allowed
        props = {'binding_refs': refs, 'director_plan': {'type': 'string', 'minLength': 1}}
        fields[key] = {'type': 'object', 'properties': props, 'required': list(props), 'additionalProperties': False}
        scope[key] = [si, hi]
        items[key] = {
            'issues': [issue['detail']],
            'current_refs': [b['binding_ref'] for b in shot['visible_characters']],
            'allowed_cast': [{'binding_ref': ref, 'person_ref': directory[ref], 'name': roster.get(directory[ref])}
                             for ref in allowed],
            'source_evidence': [units[pid] for pid in shot['source_paragraph_ids'] if pid in units],
            'source_visual_groups': [g for sid in permit['scene_ids'] for g in groups.get(sid, [])
                                     if g['source_paragraph_id'] in shot['source_paragraph_ids']],
            'locked_turns': shot.get('dialogue', []),
            'form_transitions': [v for v in permit.get('form_transitions',()) if v['paragraph_id'] in shot['source_paragraph_ids']],
            'locked_speakers': [{'turn_ref':line['turn_ref'],'person_ref':speaker}
                                for line in shot.get('dialogue',[])
                                if line.get('delivery')!='visual_only'
                                and (turn:=turns.get(line.get('turn_ref')))
                                and (speaker:=turn_owner(turn,line))],
            'director_plan': authoring_text(shot['director_plan'], payload),
        }
    inner = {'type': 'object', 'properties': fields, 'required': list(fields), 'additionalProperties': False}
    schema = {'type': 'object', 'properties': {'shot_cast': inner}, 'required': ['shot_cast'], 'additionalProperties': False}
    return {'system': ('只修指定镜头的出镜清单与导演描述中的身份写法。按当镜可见部位和原稿选择allowed_cast中实际出镜的人。'
                       '导演描述只改身份指代和确实可见的部位，保留原动作、机位、场景、对白和切点。'
                       '屏幕、联系人、群聊和对白里仅被提到的姓名保留普通文字，不能按名字加参考图。'
                       '同一人的姓名可以是屏幕文字，他的实际出镜另按本镜可见部位绑定。'
                       '非出镜受话者、临时背景群体不借用其他人的参考图。locked_speakers 按原句给出声源编号。' + ROLE_RULE + FORM_RULE),
            'payload': {'task': 'shot_cast_field_repair', 'shots': items},
            'response_format': {'type': 'json_schema', 'json_schema': {'name': 'storyboard_cast_field_repair',
                                                                    'strict': True, 'schema': schema}},
            'patch_contract': CAST_PATCH, 'candidate_before_patch': copy.deepcopy(candidate),
            'original_request': copy.deepcopy(original), 'cast_field_scope': scope}


def _affected_indices(candidate, issues):
    by_paragraph = {}
    for index, item in enumerate(candidate['segments']):
        for shot in item.get('segment', item).get('shots', []):
            for pid in shot.get('source_paragraph_ids', []):
                by_paragraph.setdefault(pid, set()).add(index)
    indices = set()
    for issue in issues:
        index = issue.get('segment_index')
        if type(index) is int and 0 <= index < len(candidate['segments']):
            indices.add(index)
        for missing in issue.get('missing_ranges', []):
            indices.update(by_paragraph.get(missing.get('source_paragraph_id'), ()))
    return sorted(indices)


def timing_error_indices(candidate, *, ordered_speech=False):
    """Find independently invalid time ranges; never judge story content."""
    bad=[]
    for index,item in enumerate(candidate.get('segments',[])):
        end=0;previous_line=-1;invalid=False
        for shot in item.get('segment',{}).get('shots',[]):
            start,stop=shot.get('start'),shot.get('end')
            if type(start) not in (int,float) or type(stop) not in (int,float) or not 0<=start<stop<=10 or start!=end:
                invalid=True;break
            end=stop
            if ordered_speech:
                continue
            for line in shot.get('dialogue',[]):
                ds,de=line.get('start'),line.get('end')
                if type(ds) not in (int,float) or type(de) not in (int,float) or not start<=ds<de<=stop or ds<previous_line:
                    invalid=True;break
                previous_line=ds
            if invalid:break
        if invalid or end!=10:bad.append(index)
    return bad


def dialogue_issues(candidate, turns):
    """Use a private episode cursor and report only source-turn coordinates."""
    from bisect import bisect_right
    from .dialogue_continuation import ledger

    positions = {}
    starts = []
    total = 0
    for turn in turns:
        ref, length = turn.get('turn_ref'), turn.get('char_length')
        if not isinstance(ref, str) or ref in positions or type(length) is not int or length <= 0:
            return [{'code':'INVALID_DIALOGUE_LEDGER'}]
        starts.append(total)
        positions[ref] = (total, total + length)
        total += length

    def source_ranges(start, end):
        ranges = []
        for turn in turns:
            ref = turn['turn_ref']
            lo, hi = positions[ref]
            a, b = max(lo, start), min(hi, end)
            if a < b:
                ranges.append({'turn_ref':ref, 'part_start':a-lo, 'part_end':b-lo,
                               'source_paragraph_id':turn.get('source_paragraph_id')})
        return ranges

    coverage = {row['turn_ref']:row for row in ledger(candidate, turns)}
    cursor = 0
    previous_parts = {ref:[] for ref in positions}
    issues = []
    for index, item in enumerate(candidate.get('segments', [])):
        for shot_index, shot in enumerate(item.get('segment', {}).get('shots', [])):
            for line_index, line in enumerate(shot.get('dialogue', [])):
                ref, a, b = line.get('turn_ref'), line.get('part_start'), line.get('part_end')
                location = {'segment_index':index, 'shot_index':shot_index, 'line_index':line_index}
                if not isinstance(ref, str) or ref not in positions or type(a) is not int or type(b) is not int:
                    issues.append({'code':'INVALID_DIALOGUE_REF', **location})
                    continue
                lo, hi = positions[ref]
                actual = {'turn_ref':ref, 'part_start':a, 'part_end':b, **location}
                if not 0 <= a < b <= hi-lo:
                    issues.append({'code':'INVALID_DIALOGUE_RANGE', **location, 'actual':actual})
                    continue
                start, end = lo+a, lo+b
                if start != cursor:
                    expected = None
                    if cursor < total:
                        turn_index = bisect_right(starts, cursor)-1
                        expected = {'turn_ref':turns[turn_index]['turn_ref'],
                                    'part_start':cursor-starts[turn_index]}
                    issue = {'code':'DIALOGUE_COVERAGE_OR_ORDER', **location,
                             'actual':actual, 'expected':expected}
                    if start > cursor:
                        issue['missing_ranges'] = source_ranges(cursor, start)
                    else:
                        overlaps = [part for part in previous_parts[ref]
                                    if part['part_start'] < b and a < part['part_end']]
                        if overlaps:
                            duplicates = []
                            for left, right in sorted((max(a, part['part_start']), min(b, part['part_end']))
                                                      for part in overlaps):
                                if duplicates and left <= duplicates[-1]['part_end']:
                                    duplicates[-1]['part_end'] = max(duplicates[-1]['part_end'], right)
                                else:
                                    duplicates.append({'turn_ref':ref, 'part_start':left, 'part_end':right})
                            issue['duplicate_ranges'] = duplicates
                            issue['previous_occurrences'] = overlaps
                    issues.append(issue)
                previous_parts[ref].append(actual)
                cursor = max(cursor, end)
    missing = [{'turn_ref':turn['turn_ref'], 'part_start':a, 'part_end':b,
                'source_paragraph_id':turn.get('source_paragraph_id')}
               for turn in turns for a, b in coverage[turn['turn_ref']]['missing_ranges']]
    if missing:
        issues.append({'code':'DIALOGUE_INCOMPLETE', 'missing_ranges':missing})
    return issues


def dialogue_identity_issues(candidate, payload, *, listeners_bound=False):
    """Check the same prepared identities on save and during repair diagnostics."""
    from .source_content import bind_listeners, advance_listener
    if not listeners_bound:
        from .snapshot_copy import copy_data
        candidate = copy_data(candidate)
        bind_listeners(candidate, payload)
    roster = payload.get('person_roster', ())
    known = {p['person_ref'] for p in roster if p.get('person_ref')}
    turns = {t.get('turn_ref'):t for t in payload.get('required_dialogue', [])}
    recipients = {}; speakers = {}; result = []
    for si, item in enumerate(candidate.get('segments', [])):
        for hi, shot in enumerate(item.get('segment', item).get('shots', [])):
            for part in shot.get('dialogue', []):
                ref=part.get('turn_ref'); turn=turns.get(ref, {})
                scope={'segment_index':si, 'shot_index':hi, 'turn_ref':ref}
                if 'addressee_ref' in part:
                    value=part['addressee_ref']
                    if value is not None and value not in known:
                        result.append({**scope,'code':'UNKNOWN_ADDRESSEE','addressee_ref':value})
                    if not advance_listener(recipients, turn, part, roster, payload):
                        result.append({**scope,'code':'INCONSISTENT_ADDRESSEE','previous_addressee_ref':recipients[ref],
                                       'addressee_ref':value,'detail':'同一原句的受话人变化缺少原文依据。只有原文明确转向另一人时才改变受话人。'})
                if turn.get('allowed_delivery') and part.get('delivery') not in turn['allowed_delivery']:
                    result.append({**scope,'code':'UNSUPPORTED_DELIVERY','delivery':part.get('delivery')})
                choice=part.get('speaker_choice')
                if choice is not None and (not turn.get('ambiguous_visual')
                        or part.get('delivery')=='visual_only' or choice not in turn.get('allowed_speaker_choices', [])):
                    result.append({**scope,'code':'UNSUPPORTED_SPEAKER_CHOICE','detail':'对白改绑了没有原文依据的说话人。'})
                if part.get('delivery')!='visual_only' and turn:
                    speaker=choice or turn.get('speaker_ref')
                    if speakers.setdefault(ref,speaker)!=speaker:
                        result.append({**scope,'code':'INCONSISTENT_SPEAKER','detail':'同一原句的连续片段必须由同一说话人发声。'})
    return result


def _speech_counts(text):
    return (len(re.findall(r'[\u3400-\u9fff]', text)),
            len(re.findall(r"[A-Za-z]+(?:[’'-][A-Za-z]+)*", text)))


# Source-owned acting cue. Only the performance direction in this speaker's
# heading counts, never punctuation, model prose or words inside the line.
_BRISK = re.compile(r'激动|急切|焦急|急促|急声|急喊|急道|急忙|急吼|慌张|惊慌|暴怒|暴吼|怒吼|愤怒|气急|发狂|语速(?:很|加|稍)?快|抢白|(?:^|[，、, ])急(?:$|[，、, ])|\b(?:agitated|excited|frantic|urgent(?:ly)?|hurried(?:ly)?|furious(?:ly)?|angry|angrily|rapidly|speaking quickly)\b',re.I)
_MEASURED = re.compile(r'缓慢|慢慢|慢声|放慢|语速慢|一字一顿|结巴|哽咽|断断续续|迟疑|停顿|不急|并不|没有|不再|压下|强压|克制|冷静|平静|\b(?:not|no longer|slowly|hesitant|stammering|measured|calmly|deliberately)\b',re.I)
BRISK_FACTOR = 1.12


def brisk_turns(payload):
    by_id={u.get('paragraph_id'):u for u in payload.get('source_units',()) if u.get('kind')=='dialogue' and not u.get('analysis_only')}
    result=set()
    for t in payload.get('required_dialogue',()):
        unit=by_id.get(t.get('source_paragraph_id'))
        if not unit or not t.get('turn_ref') or t.get('allowed_delivery')==['visual_only']:
            continue
        heading=re.split(r'[：:]',unit.get('text') or '',maxsplit=1)[0]
        if heading==(unit.get('text') or ''):
            continue
        cue=' '.join(re.findall(r'[（(]([^()（）\n]{1,100})[）)]',heading))
        if _BRISK.search(cue) and not _MEASURED.search(cue):
            result.add(t['turn_ref'])
    return result


def paced_payload(payload):
    refs=brisk_turns(payload)
    if not refs or all(t.get('source_pace')=='brisk' for t in payload['required_dialogue'] if t.get('turn_ref') in refs):
        return payload
    turns=[dict(t,source_pace='brisk') if t.get('turn_ref') in refs else t for t in payload['required_dialogue']]
    for t in turns:
        if t.get('source_pace')=='brisk':
            t['audible_seconds_floor']=math.ceil(speech_seconds(t['text'], t)*100)/100
    return {**payload,'required_dialogue':turns}


def _pace_allowance(text,turn):
    if not turn or turn.get('source_pace')!='brisk':
        return 0.
    han,words=_speech_counts(text)
    return (han/6+words/3.4)*(1-1/BRISK_FACTOR)


def speech_seconds(text, turn=None):
    """Existing validator's speech floor, including mixed language and pauses.

    This is a lower bound for planning, not a delivery speed or a speech clock.
    Keep final sentence punctuation trimming identical to retained validation.
    """
    han, words = _speech_counts(text)
    pauses = len(re.findall(r'[，、；。！？,.!?;]+|[…—]+', text.rstrip('。！？.!?'))) * .12
    return han / 6 + words / 3.4 + pauses - _pace_allowance(text,turn)


def _ordered_speech_estimate(lines, by_ref):
    """Estimate a shot's audible source words and pauses without assigning speech timestamps."""
    text_parts = []
    allowance = 0.
    previous=None
    for part in lines:
        if part.get('delivery') == 'visual_only':
            continue
        text = by_ref.get(part.get('turn_ref'), {}).get('text')
        lo, hi = part.get('part_start'), part.get('part_end')
        if isinstance(text, str) and type(lo) is int and type(hi) is int and 0 <= lo < hi <= len(text):
            if previous==(part['turn_ref'],lo):
                text_parts[-1]+=text[lo:hi]
            else:
                text_parts.append(text[lo:hi])
            previous=(part['turn_ref'],hi)
            allowance += _pace_allowance(text[lo:hi],by_ref[part['turn_ref']])
    text = ' '.join(text_parts)
    han, words = _speech_counts(text)
    minimum = speech_seconds(text) - allowance + max(0, len(text_parts)-1)*.12
    return han, words, minimum


def attach_initial_pacing(request):
    """Give first-pass planning the same rough speech floor as validation."""
    turns = request.get('payload', {}).get('required_dialogue', [])
    flagged = False
    for turn in turns:
        ref, text = turn.get('turn_ref'), turn.get('text')
        if not ref or not isinstance(text, str) or not text:
            continue
        seconds = 0 if turn.get('allowed_delivery') == ['visual_only'] else speech_seconds(text,turn)
        # Round upward so the displayed estimate never understates validation.
        turn['audible_seconds_floor'] = math.ceil(seconds * 100) / 100
        flagged = True
    if flagged and 'audible_seconds_floor' not in request['system']:
        request['system'] += (
            '\n先给每句锁定原文对白留时长，再由模型安排每个10秒段的2至4镜和自然切点。'
            'required_dialogue的audible_seconds_floor与本地校验采用相同的中英文及标点停顿估算，是整句发声的最低时长参考，'
            '不是要求加速或预设镜头。仅视觉文字为0；允许视觉呈现的歧义条目仅在实际发声时使用此估算。'
            '按自然语速合计全部发言和必要停顿，同一句跨镜连续发声可合计时间，另计不能并行的动作。全段可用满10秒，不固定留白。'
            '先在十秒段内重排切点，仍放不下就在完整词或自然意群停顿处接到新的10秒段；不得删改、重复或打乱原话。'
            '画面切到听者闭口反应或原文动作时，原说话人的声音可跨镜连续，保持原说话人、音色、受话人和发声方式。'
            '英文长句按情绪和自然语速分配，保留明确停顿。跨段续句紧接下一段首镜，除非原稿明确有打断或停顿。'
            '只安排镜头切点与连续原文范围，不编对白开口、闭口或发声起止时间码。'
        )


def deduplicate_audible_runs(candidate, turns):
    """Retain one exact source cover of a consecutive repeated audible turn.

    Only when all candidates resolve the same identity/listener/location, with
    source-supported delivery. Never drop a distinct turn, missing words,
    visual-only material, or speech whose ownership/delivery is ambiguous.
    """
    from itertools import groupby
    by_ref={t['turn_ref']:t for t in turns}
    shots=[s for r in candidate.get('segments',[]) for s in r.get('segment',r).get('shots',[])]
    flat=[(n,i,line) for n,s in enumerate(shots) for i,line in enumerate(s.get('dialogue',[]))]
    removed=set();audit=[]
    for ref, items in groupby(flat,key=lambda x:x[2].get('turn_ref')):
        run=list(items);t=by_ref.get(ref)
        if len(run)<2 or not t or t.get('ambiguous_visual') or t.get('ambiguous_visual_mixed'):continue
        end=len(t.get('text',''))
        def valid(line):
            a,b=line.get('part_start'),line.get('part_end')
            return (type(a) is int and type(b) is int and 0<=a<b<=end
                and not {'start','end'}.intersection(line)
                and line.get('delivery') in ('source','off_screen')
                and line.get('delivery') in (t.get('allowed_delivery') or ['source','off_screen']))
        if not all(valid(line) for _,_,line in run):continue
        if len({shots[n].get('scene_ref') for n,_,_ in run})!=1:continue
        attrs=('speaker_choice','voice_evidence_ref','voice_gender','voice_stage')
        if len({tuple(line.get(k) for k in attrs) for _,_,line in run})!=1:continue
        listeners={line.get('addressee_ref') for _,_,line in run}
        if len(listeners)>1:
            # Two adjacent copies of a full line. Prefer the existing explicit
            # address only when the other copy is unspecified, not contradictory.
            if (len(run)!=2 or run[1][0]!=run[0][0]+1 or None not in listeners or len(listeners)!=2
                or len({line['delivery'] for _,_,line in run})!=1
                or any(line['part_start'] or line['part_end']!=end for _,_,line in run)
                or not t.get('source_paragraph_id') or not shots[run[0][0]].get('scene_ref')
                or any(t['source_paragraph_id'] not in shots[n].get('source_paragraph_ids',[]) for n,_,_ in run)):
                continue
            address=next(iter(listeners-{None}))
            if not address or address==t.get('speaker_ref'):continue
            listener=t.get('source_listener')
            if listener and (not isinstance(listener,dict) or listener.get('person_ref')!=address):continue
        if sum(line['part_end']-line['part_start'] for _,_,line in run)<=end:continue
        # Select an existing ordered, full cover by minimizing overloaded
        # delivery windows. No new content or artificial range is inferred.
        dp={0:(0.0,())}
        for n,i,line in run:
            if len(listeners)>1 and not line.get('addressee_ref'):continue
            a,b=line['part_start'],line['part_end']
            if a not in dp:continue
            shot=shots[n]
            lo,hi=shot.get('start'),shot.get('end')
            if type(lo) not in (int,float) or type(hi) not in (int,float):continue
            other=[d for d in shot.get('dialogue',[]) if d.get('turn_ref')!=ref]
            seconds=_ordered_speech_estimate(other+[line],by_ref)[2]
            excess=max(0.0,seconds-(hi-lo))
            cost,selected=dp[a];choice=(cost+excess,( *selected,(n,i)))
            if b not in dp or choice<dp[b]:dp[b]=choice
        if end not in dp:continue
        selected=set(dp[end][1])
        dropped={(n,i) for n,i,_ in run}-selected
        if not dropped:continue
        removed.update(dropped)
        audit.append({'turn_ref':ref,'removed_count':len(dropped),'retained_full_original':True})
    for n,shot in enumerate(shots):
        if removed:shot['dialogue']=[line for i,line in enumerate(shot.get('dialogue',[])) if (n,i) not in removed]
    return audit


def _speech_over_capacity(minimum, duration):
    # Keep the prior long-line tolerance, but give brief interjections a
    # proportionate margin: a short, natural single word need not be split,
    # while an arbitrarily tiny shot cannot contain it.
    return minimum > 0 and minimum > duration + min(.35, minimum * .35)


def segment_speech_estimates(shots, by_ref):
    """Budget a continuous turn over its own adjacent shots, without retiming the saved plan."""
    estimates = [_ordered_speech_estimate(s.get('dialogue', ()), by_ref) for s in shots]
    if len(shots) < 2:
        return estimates
    available = []
    for s in shots:
        lo, hi = s.get('start'), s.get('end')
        if type(lo) not in (int, float) or type(hi) not in (int, float) or not 0 <= lo < hi <= 10:
            return estimates
        available.append(hi-lo)
    # Timing can float only along an explicitly linked turn. A silent shot,
    # another speaker, another segment or a discontinuous source range ends it.
    runs = []
    for i, shot in enumerate(shots):
        for part in shot.get('dialogue', ()):
            if part.get('delivery') == 'visual_only':
                continue
            ref = part.get('turn_ref')
            if 'start' in part or 'end' in part or ref not in by_ref:
                return estimates
            if runs:
                prev, last = runs[-1][-1]
                if (i == prev+1 and shots[prev]['end'] == shot['start']
                        and last.get('turn_ref') == ref and last.get('speaker_choice') == part.get('speaker_choice')
                        and type(part.get('part_start')) is int and last.get('part_end') == part['part_start']):
                    runs[-1].append((i,part))
                    continue
            runs.append([(i,part)])
    seconds = [s for _,_,s in estimates]
    for run in runs:
        if len(run) < 2:
            continue
        # Reserve every other line and speaker change in its own shot.
        room = []
        for i, part in run:
            cost = _ordered_speech_estimate([part],by_ref)[2]
            room.append(available[i] - (seconds[i]-cost))
        total = _ordered_speech_estimate([dict(run[0][1],part_end=run[-1][1].get('part_end'))],by_ref)[2]
        if min(room) <= 0 or not 0 < total <= sum(room):
            continue
        share = total/sum(room)
        for (i,_), free in zip(run,room):
            seconds[i] = available[i] - free*(1-share)
    return [(han,words,t) for (han,words,_),t in zip(estimates,seconds)]


def comfortable_cuts(shots, estimates, by_ref=None):
    """Best-effort cut placement. Never change source ranges or reject for pace."""
    if any('start' in d or 'end' in d for h in shots for d in h.get('dialogue', ())):
        return None
    lengths = [h['end'] - h['start'] for h in shots]
    if not any(words >= 5 and not han and words > dur * 3 + .001
               for (han, words, _), dur in zip(estimates, lengths)):
        return None
    # Do not stretch an emotionally brisk line toward the default reading rate.
    factors=[]
    for shot in shots:
        parts=[d for d in shot.get('dialogue',()) if d.get('delivery')!='visual_only']
        fast=parts and all((by_ref or {}).get(d.get('turn_ref'),{}).get('source_pace')=='brisk' for d in parts)
        factors.append(BRISK_FACTOR if fast else 1.)
    for rate in (2.85, 3.0):
        need = [max(seconds, words/(rate*factor)) if not han and words else seconds
                for (han, words, seconds),factor in zip(estimates,factors)]
        # Preserve real action time. Do not compress a source action to a flash.
        targets = [100 * max(min(dur, 1.), seconds, dur * (.66 if not seconds else .60))
                   for dur, seconds in zip(lengths, need)]
        floors = [math.ceil(t - 1e-7) for t in targets]
        # A 30-word turn can fill exactly 10 s. Rounding each shot up
        # independently can invent one or two extra ticks.
        if sum(floors) > 1000 and sum(targets) <= 1000.000001:
            order = sorted(range(len(floors)), key=lambda i: floors[i]-targets[i], reverse=True)
            for i in order[:sum(floors)-1000]:
                floors[i] -= 1
        remain = sum(floors)
        if remain > 1000:
            continue
        cuts = [0]
        for h, reserve in zip(shots[:-1], floors):
            remain -= reserve
            cuts.append(max(cuts[-1] + reserve, min(round(h['end']*100), 1000-remain)))
        ticks = [n/100 for n in cuts] + [10]
        if all(h['end']==v for h,v in zip(shots,ticks[1:])):
            return None
        for h, lo, hi in zip(shots,ticks,ticks[1:]):
            h.update(start=lo, end=hi)
        return ticks[1:-1]
    return None


def rebalance_dialogue_cuts(candidate, turns):
    """Move existing cuts only when the same shots and dialogue can still fit in ten seconds."""
    by_ref = {turn['turn_ref']: turn for turn in turns}
    changes = []
    for index, item in enumerate(candidate.get('segments', [])):
        shots = item.get('segment', item).get('shots', [])
        bounds = [0] + [shot.get('end') for shot in shots]
        if len(shots) < 2 or bounds[-1] != 10 or any(
            type(right) not in (int, float) or not left < right or shot.get('start') != left
            for shot, left, right in zip(shots, bounds, bounds[1:])
        ):
            continue
        durations = [right - left for left, right in zip(bounds, bounds[1:])]
        estimates = segment_speech_estimates(shots, by_ref)
        if not any(_speech_over_capacity(minimum, duration)
                   for (_, _, minimum), duration in zip(estimates, durations)):
            # The rejection floor is deliberately lenient. For new automatic
            # plans, use available slack before settling for rushed delivery.
            # A visual cut is not the deadline of a linked voice.
            natural = None if any(
                a.get('dialogue') and b.get('dialogue') and
                a['dialogue'][-1].get('turn_ref') == b['dialogue'][0].get('turn_ref')
                for a,b in zip(shots,shots[1:])) else comfortable_cuts(shots, estimates, by_ref)
            if natural:
                changes.append({'segment_index': index, 'before': bounds[1:-1], 'after': natural})
            continue
        # Preserve up to a second of the existing visual beat, even for silent shots.
        minimums = [max(1, min(10, math.floor(duration * 10)), math.ceil(minimum * 10))
                    for duration, (_, _, minimum) in zip(durations, estimates)]
        if sum(minimums)>100:
            # Only borrow the spare part of a brief spoken beat. Keep the
            # original visual reserve on silent shots and the full speech floor.
            minimums=[min(reserve,max(8,math.ceil(seconds*10))) if 0<seconds<1 else reserve
                      for reserve,(_,_,seconds) in zip(minimums,estimates)]
            if sum(minimums)>100:continue
        cuts = [0]
        remaining = sum(minimums)
        for current, duration in zip(bounds[1:-1], minimums):
            remaining -= duration
            cuts.append(max(cuts[-1] + duration, min(round(current * 10), 100 - remaining)))
        new_bounds = [cut / 10 for cut in cuts] + [10]
        for shot, start, end in zip(shots, new_bounds, new_bounds[1:]):
            shot.update(start=start, end=end)
        changes.append({'segment_index': index, 'before': bounds[1:-1], 'after': new_bounds[1:-1]})
    return changes


def dialogue_timing_issues(candidate, turns=(), *, ordered_speech=False):
    """Locate contradictions in a segment clock using only frozen speech ranges."""
    by_ref = {turn.get('turn_ref'): turn for turn in turns}
    issues = []
    for index, item in enumerate(candidate.get('segments', [])):
        previous_start = -1
        previous_audible_end = 0
        previous_audible_ref = None
        shots = item.get('segment', item).get('shots', [])
        estimates = segment_speech_estimates(shots, by_ref) if ordered_speech else ()
        for shot_index, shot in enumerate(shots):
            lo, hi = shot.get('start'), shot.get('end')
            lines = shot.get('dialogue', [])
            if ordered_speech and type(lo) in (int, float) and type(hi) in (int, float) and lo < hi:
                han, words, minimum = estimates[shot_index]
                if _speech_over_capacity(minimum, hi-lo):
                    issues.append({'code': 'COMPRESSED_DIALOGUE', 'segment_index': index, 'shot_index': shot_index,
                                   'shot_start': lo, 'shot_end': hi, 'estimated_seconds': round(minimum, 2),
                                   'detail': f'片段{index+1}第{shot_index+1}镜对白过密：'
                                             f'{han}个汉字、{words}个英文词及停顿至少约需{minimum:.1f}秒，'
                                             f'该镜仅有{hi-lo:g}秒。重排切点或在自然意群处接到下一个十秒段。'})
            for line in lines:
                start, end = line.get('start'), line.get('end')
                ref = line.get('turn_ref')
                scope = f'片段{index + 1}镜头{shot_index + 1}（{ref}）'
                details = {'segment_index': index, 'shot_index': shot_index, 'turn_ref': ref,
                           'shot_start': lo, 'shot_end': hi, 'dialogue_start': start, 'dialogue_end': end,
                           'previous_dialogue_start': previous_start}
                if ('voice_stage' in line and not (line.get('voice_stage') == 'unknown' and line.get('voice_gender') == 'unknown')
                        and not line.get('voice_evidence_ref')):
                    issues.append({**details, 'code': 'MISSING_VOICE_EVIDENCE',
                                   'detail': f'对白年龄阶段的来源编号缺失或未发行：{scope}'})
                if ordered_speech:
                    continue
                if (any(type(value) not in (int, float) for value in (lo, hi, start, end))
                        or not lo <= start < end <= hi or start < previous_start):
                    issues.append({**details, 'code': 'INVALID_DIALOGUE_TIMING',
                                   'detail': f'对白时间无效、顺序倒退或超出所属镜头：{scope}为{start}–{end}秒，镜头为{lo}–{hi}秒'})
                    continue
                previous_start = start
                if line.get('delivery') == 'visual_only':
                    continue
                if start < previous_audible_end - 1e-9:
                    issues.append({**details, 'code': 'OVERLAPPING_DIALOGUE',
                                   'previous_audible_end': previous_audible_end,
                                   'previous_audible_ref': previous_audible_ref,
                                   'detail': f'对白时间重叠：{scope}从{start}秒开始，前一句（{previous_audible_ref}）到{previous_audible_end}秒才结束'})
                if end > previous_audible_end:
                    previous_audible_end, previous_audible_ref = end, ref
                text = by_ref.get(ref, {}).get('text')
                a, b = line.get('part_start'), line.get('part_end')
                if not isinstance(text, str) or type(a) is not int or type(b) is not int or not 0 <= a < b <= len(text):
                    continue
                # Only flag extreme physical compression. Natural pace is planned
                # by the model. Neither a short interjection nor silence is gated.
                spoken = text[a:b]
                words = len(re.findall(r"[A-Za-z]+(?:[’'-][A-Za-z]+)*", spoken))
                han = len(re.findall(r'[\u3400-\u9fff]', spoken))
                if (words >= 7 and words / (end - start) > 8) or (han >= 9 and han / (end - start) > 12):
                    issues.append({**details, 'code': 'COMPRESSED_DIALOGUE',
                                   'detail': f'对白时间过短：{scope}把{words}个拉丁词和{han}个汉字放进{end - start:.3f}秒'})
    return issues


def shot_timing_issues(candidate):
    """Describe invalid shot boundaries in the source segment's ten-second clock."""
    issues=[]
    for index,item in enumerate(candidate.get('segments',[])):
        previous=0
        for shot_index,shot in enumerate(item.get('segment',{}).get('shots',[])):
            start,end=shot.get('start'),shot.get('end')
            if (type(start) not in (int,float) or type(end) not in (int,float)
                    or not 0<=start<end<=10 or start!=previous):
                issues.append({'code':'INVALID_SHOT_TIMING','segment_index':index,'shot_index':shot_index,
                    'shot_start':start,'shot_end':end,'previous_shot_end':previous})
            previous=end
        if previous!=10:issues.append({'code':'SEGMENT_NOT_COVERED','segment_index':index,'last_shot_end':previous,'required_end':10})
    return issues


def dialogue_gap_context(turns,issues):
    """Expose exact source excerpts and neighbouring turns as model-only facts."""
    indexes={turn.get('turn_ref'):i for i,turn in enumerate(turns) if isinstance(turn,dict)}
    def summary(i):
        if i<0 or i>=len(turns):return None
        row=turns[i]
        return {k:copy.deepcopy(row.get(k)) for k in ('turn_ref','source_paragraph_id','speaker','speaker_ref','voice_mode','text')}
    result=[];seen=set()
    for issue in issues:
        for missing in issue.get('missing_ranges',[]):
            ref=missing.get('turn_ref');start=missing.get('part_start');end=missing.get('part_end');i=indexes.get(ref)
            if i is None or type(start) is not int or type(end) is not int:continue
            turn=turns[i];text=turn.get('text')
            if not isinstance(text,str) or not 0<=start<end<=len(text):continue
            key=(ref,start,end)
            if key in seen:continue
            seen.add(key);result.append({'turn':summary(i),'part_start':start,'part_end':end,
                'missing_text':text[start:end],'previous_turn':summary(i-1),'next_turn':summary(i+1)})
    return result


def independent_reference_issues(candidate,request):
    """Run existing source and scene-reference checks even when timing fails."""
    from .storyboard_coverage import missing_actions
    from .scene_reference_integrity import check as check_scene
    from .video_reference_binding import budget_issues
    result=budget_issues(candidate,request)+[{'code':'MISSING_ACTION_ANCHOR','paragraph_id':pid,'detail':'分镜缺少动作来源段落引用：'+pid}
            for pid in missing_actions(candidate,request)]
    # Independent shots must all reach the repair request; checking the whole
    # episode once stops at the first location/time error and hides the rest.
    for si,item in enumerate(candidate.get('segments',[])):
        for hi,shot in enumerate(item.get('segment',item).get('shots',[])):
            probe={'segments':[{'segment':{'shots':[shot]}}]}
            try:check_scene(probe,request)
            except ValueError as exc:
                detail=str(exc).replace('第1段第1镜',f'第{si+1}段第{hi+1}镜',1)
                result.append({'code':'SCENE_REFERENCE','segment_index':si,'shot_index':hi,'detail':detail})
    from .scene_look_integrity import issue_detail, issues as scene_binding_issues
    for row in scene_binding_issues(candidate,request):
        if row.get('unresolved_scene_scope') or row.get('location_mismatch'):
            code = 'SCENE_SCOPE_REFERENCE'
        elif 'prop_ref' in row:
            code = 'SCENE_PROP_REFERENCE'
        elif row.get('outside_scene_cast') or row.get('nonvisual_presence'):
            code = 'SCENE_CAST_REFERENCE'
        else:
            code = 'SCENE_LOOK_REFERENCE'
        result.append({'code':code, **row, 'detail':issue_detail(row)})
    def collect(value,key):
        found=[]
        if isinstance(value,dict):
            for k,v in value.items():
                if k==key and isinstance(v,str):found.append(v)
                found.extend(collect(v,key))
        elif isinstance(value,list):
            for v in value:found.extend(collect(v,key))
        return found
    for key in ('binding_ref','turn_ref'):
        allowed=set(collect(request.get('payload',{}),key))
        for ref in dict.fromkeys(collect(candidate,key)):
            if ref not in allowed:result.append({'code':'UNISSUED_REFERENCE','field':key,'ref':ref})
    return result


def repeated_scene_cast_conflict(previous_request, next_request):
    """Identify a retained missing-cast conflict after a repair with that same frozen cast."""
    def conflict_key(row):
        return (row.get('scene_id'), row.get('person_ref'))

    before = previous_request.get('payload', {}).get('technical_issues') or []
    after = next_request.get('payload', {}).get('technical_issues') or []
    if (not previous_request.get('patch_contract') or not isinstance(after, list) or not after
            or not all(row.get('outside_scene_cast') for row in after)):
        return None
    keys = {conflict_key(row) for row in before if row.get('outside_scene_cast')}
    if {conflict_key(row) for row in after} == keys:
        return after[0].get('detail')
    return None


def silent_tail_index(candidate):
    """Only a sole empty-dialogue 10–10 final shot after a complete segment."""
    bad=timing_error_indices(candidate)
    if len(bad)!=1:return None
    index=bad[0];rows=candidate.get('segments',[])
    shots=rows[index].get('segment',{}).get('shots',[])
    if len(shots)<2:return None
    tail=shots[-1]
    if tail.get('start')!=10 or tail.get('end')!=10 or tail.get('dialogue')!=[]:return None
    if shots[-2].get('end')!=10:return None
    # No other shot in the same segment may be invalid.
    probe=copy.deepcopy(rows[index]);probe.get('segment',{})['shots']=copy.deepcopy(shots[:-1])
    if timing_error_indices({'segments':[probe]}):return None
    return index


def build_silent_tail(original_request,candidate,index):
    """Ask only for an additional silent segment; retain all existing dialogue."""
    rows=candidate['segments'];tail=rows[index]['segment']['shots'][-1];payload=original_request['payload']
    units=payload.get('source_units',[]);positions={u.get('paragraph_id'):i for i,u in enumerate(units)}
    anchors=[p for p in tail.get('source_paragraph_ids',[]) if p in positions];indexes=set()
    for anchor in anchors:
        i=positions[anchor];indexes.update(range(max(0,i-2),min(len(units),i+3)))
    if not indexes:raise ValueError('零时长镜头缺少可定位原文。')
    selected={k:copy.deepcopy(v) for k,v in payload.items() if k not in ('source_units','required_dialogue')}
    selected.update(task='storyboard_silent_tail_repair',source_units=[copy.deepcopy(units[i]) for i in sorted(indexes)],
        required_dialogue=[],zero_duration_shot=copy.deepcopy(tail),
        preceding_segment=copy.deepcopy(rows[index]),next_segment=copy.deepcopy(rows[index+1]) if index+1<len(rows) else None)
    schema=original_request['response_format']['json_schema']['schema'];item=copy.deepcopy(schema['properties']['segments']['items'])
    item['properties']['segment']['properties']['shots']['items']['properties']['dialogue']['maxItems']=0
    output={'type':'object','properties':{'append_segment':item},'required':['append_segment'],'additionalProperties':False}
    system=('仅根据zero_duration_shot和相邻原文，为已经锁定的分镜补充一个独立十秒无对白片段。'
        '前面所有分镜和对白均已锁定，不要重写、重复或转移任何对白；新片段所有镜头dialogue必须为空。'
        '保留原镜头的可见反应、人物站位、场景及原文依据，不增加剧情、音乐或字幕；与preceding_segment及next_segment保持连续。'
        '新片段镜头时间从0到10连续覆盖，使用已签发的场景和人物资产编号。只返回规定JSON。'
        +MUSIC+' '+OVERLAYS+_scoped_directing_rules(original_request))
    return {'system':system,'payload':selected,'response_format':{'type':'json_schema','json_schema':{'name':'storyboard_silent_tail_repair','strict':True,'schema':output}},
        'patch_contract':SILENT_TAIL_CONTRACT,'silent_tail_index':index,'candidate_before_patch':copy.deepcopy(candidate),
        'original_request':copy.deepcopy(original_request)}


def build_full_dialogue(original_request,candidate,issues):
    """One complete-episode repair using the frozen source and retained receipt."""
    payload=copy.deepcopy(original_request['payload'])
    payload.pop('task', None)
    diagnostic_candidate = _diagnostic_candidate(candidate) if any(
        issue['code'] == 'INVALID_STRUCTURE' for issue in issues) else candidate
    payload.update(task_mode='REPAIR_EPISODE', candidate=copy.deepcopy(diagnostic_candidate),
                   technical_issues=copy.deepcopy(issues))
    from .shot_identity import POLICY, prepare as prepare_identity
    from .dialogue_continuation import ledger
    identity_mode = payload.get('shot_identity_policy') == POLICY
    # Keep the dialogue diagnostics focused. The original turns and candidate
    # still supply complete episode context.
    if identity_mode:
        from .dialogue_boundaries import prepare as prepare_boundaries
        prepare_boundaries(payload)
    continuity = ledger(diagnostic_candidate, payload.get('required_dialogue', []))
    payload['dialogue_continuation_status'] = [row for row in continuity if not row['complete']]
    if identity_mode:
        missing_by_turn = {row['turn_ref']: row['missing_ranges'] for row in continuity}
        for issue in payload['technical_issues']:
            reported = issue.get('missing_ranges', [])
            if not reported or issue['code'] not in ('DIALOGUE_COVERAGE_OR_ORDER', 'DIALOGUE_INCOMPLETE'):
                continue
            actual_missing = []
            for row in reported:
                for lo,hi in missing_by_turn.get(row['turn_ref'], []):
                    start,end=max(lo,row['part_start']),min(hi,row['part_end'])
                    if start<end:
                        actual_missing.append({**row,'part_start':start,'part_end':end})
            issue['missing_ranges'] = actual_missing
            if not actual_missing and issue['code'] == 'DIALOGUE_COVERAGE_OR_ORDER':
                issue['detail'] = '原句已在候选中，但位置不符合原文顺序。按接续清单移动已有范围，同一范围只能出现一次。'
    if not identity_mode:
        payload['dialogue_gap_context']=dialogue_gap_context(payload.get('required_dialogue',[]),issues)
    from .storyboard_prompt_contract import apply as apply_prompt_contract
    original_system = _LEGACY_ACTOR_INSTRUCTION.sub(lambda _: ACTOR_INSTRUCTION.lstrip('\n'), original_request['system'])
    system=(apply_prompt_contract(original_system,payload,original_request['response_format'])+'\n整集返修以完整原稿为准。candidate是未通过验收、可能只覆盖局部的候选，仅供定位和参考。'
        '重新核对本集完整原文与全部对白，输出完整整集分镜；按原始对白顺序完整保留每个人的每个字符及声音类别，'
        '不增加剧情，不改人物身份、已锁定服装、场景和原动作。重新安排必要的动作、停顿、对白与镜头时间，'
        '需要时增加十秒片段，不以删减、重复或不自然压缩对白凑时长；每段固定十秒，有声对白依原稿顺序接续。'
        'dialogue_gap_context列出具体缺失原句或字符、前后原对白及说话人；这些是必需保留的原文，不得忽略或重复。'
        'technical_issues中的segment_index、shot_index和line_index从0开始。actual和expected各自的part_start、part_end只相对于该对象的turn_ref；expected为null表示原稿对白已排完。按逐句账本核对缺失与重复。'
        '候选中正确的剧情和镜头意图尽量保留；逐项核对全部对白、时间、场景和资产引用后只输出完整JSON。')
    if identity_mode:
        system = system.replace('dialogue_gap_context列出具体缺失原句或字符、前后原对白及说话人；这些是必需保留的原文，不得忽略或重复。',
            'dialogue_continuation_status只列出现有候选的对白缺口、重复或乱序。先处理这些行，再核对本集完整对白清单。'
            'missing_ranges才是确实缺失的字符。parts已有完整范围而out_of_order=true时移动该范围，不复制或另补。'
            '遇到缺口，按对应turn_ref的原句与pause_candidate_offsets重新安排连续范围，在resume_before_turn_ref开始前接完；'
            '单词内部的旧切点必须移到完整词或意群边界，剩余空间不足就增加十秒片段。原句只在required_dialogue保留。')
    result = {'system':system,'payload':payload,'response_format':copy.deepcopy(original_request['response_format']),
        'patch_contract':FULL_DIALOGUE_CONTRACT,'candidate_before_patch':copy.deepcopy(candidate),
        'original_request':copy.deepcopy(original_request)}
    if identity_mode:
        prepare_identity(result)
    return result


def _canonical_dialogue_parts(items, *, lock_delivery=False):
    """Compare exact source ranges while permitting contiguous splits of a turn."""
    out=[]
    for item in items:
        for shot in item.get('segment',{}).get('shots',[]):
            for part in shot.get('dialogue',[]):
                ref=part.get('turn_ref');start=part.get('part_start');end=part.get('part_end')
                if not isinstance(ref,str) or type(start) is not int or type(end) is not int or start>=end:raise ValueError('对白引用范围无效。')
                voice = ()
                if lock_delivery:
                    voice = (part.get('delivery', 'source'), part.get('speaker_choice'),
                             part.get('voice_stage'), part.get('voice_gender'), part.get('voice_evidence_ref'),part.get('addressee_ref'))
                if out and out[-1][0] == ref and out[-1][2] == start and out[-1][3:] == voice:
                    out[-1] = (ref, out[-1][1], end, *voice)
                else:
                    out.append((ref, start, end, *voice))
    return out


def expected_range_dialogue_parts(candidate, turns, start_index, end_index):
    result = _expected_dialogue_windows(candidate, turns, [(start_index, end_index)])
    return result[0] if result is not None else None


def _expected_dialogue_windows(candidate, turns, windows):
    """Recover exact source spans between ordered, unchanged dialogue runs."""
    positions={};total=0
    for turn in turns:
        ref=turn.get('turn_ref');length=turn.get('char_length')
        if not isinstance(ref,str) or ref in positions or type(length) is not int or length<=0:return None
        positions[ref]=(total,total+length);total+=length
    def collect(items):
        result=[]
        for item in items:
            for shot in item.get('segment',{}).get('shots',[]):
                for line in shot.get('dialogue',[]):
                    ref=line.get('turn_ref');a=line.get('part_start');b=line.get('part_end')
                    if ref not in positions or type(a) is not int or type(b) is not int:return None
                    start,end=positions[ref]
                    if not 0<=a<b<=end-start:return None
                    result.append((start+a,start+b))
        return result
    rows=candidate.get('segments',[])
    untouched=[]
    cursor=0
    for start,end in windows:
        if not cursor<=start<end<=len(rows):
            return None
        untouched.append(collect(rows[cursor:start]))
        cursor=end
    untouched.append(collect(rows[cursor:]))
    if any(run is None for run in untouched) or any(not run for run in untouched[1:-1]):
        return None
    if untouched[0] and untouched[0][0][0]!=0:
        return None
    if untouched[-1] and untouched[-1][-1][1]!=total:
        return None
    if any(end!=start for run in untouched for (_,end),(start,_) in zip(run,run[1:])):
        return None
    result=[]
    for before,after in zip(untouched,untouched[1:]):
        left=before[-1][1] if before else 0
        right=after[0][0] if after else total
        if left>right:
            return None
        parts=[]
        for ref,(lo,hi) in positions.items():
            a,b=max(lo,left),min(hi,right)
            if a<b:
                parts.append({'turn_ref':ref,'part_start':a-lo,'part_end':b-lo})
        result.append(parts)
    return result


def expected_segment_dialogue_parts(candidate, turns, index):
    return expected_range_dialogue_parts(candidate,turns,index,index+1)


def _tail_dialogue_scope(candidate, turns):
    """Prove a complete ordered prefix and a missing suffix in the final turn."""
    from .dialogue_continuation import ledger
    rows = ledger(candidate, turns)
    segments = candidate.get('segments', [])
    if len(segments) < 2 or not rows or not all(row['complete'] for row in rows[:-1]):
        return None
    tail = rows[-1]
    parts = tail['parts']
    if not parts or tail['duplicate_ranges'] or any(part['out_of_order'] for part in parts):
        return None
    last_index = len(segments) - 1
    end = parts[-1]['range'][1]
    if parts[-1]['segment_index'] != last_index or tail['missing_ranges'] != [[end, tail['required_range'][1]]]:
        return None
    expected = expected_range_dialogue_parts(candidate, turns, last_index, last_index+1)
    return (last_index, expected) if expected else None


def has_tail_dialogue_scope(job):
    try:
        from .storyboard_cut_points import INLINE_CUTS, materialize
        original, raw = retained_candidate(job)
        if not original.get(INLINE_CUTS) or job.get('request', {}).get('tail_dialogue_repair'):
            return False
        candidate, _ = decode_response(raw)
        materialize(candidate, original)
        return bool(_tail_dialogue_scope(candidate, original['payload']['required_dialogue']))
    except (ValueError, KeyError, TypeError, AttributeError):
        return False


def _previous_final_shot(segment):
    shots = segment.get('segment', {}).get('shots') or []
    if not shots:
        return None
    return {key:copy.deepcopy(shots[-1][key]) for key in ('scene_ref', 'shot_scale', 'director_plan',
            'visible_characters', 'prop_refs', 'source_paragraph_ids') if key in shots[-1]}


def _action_repair_range(candidate, payload, paragraph_id):
    # A missing visible action belongs to its frozen source scene, not the
    # next segment just because its closest following paragraph is a heading.
    from .storyboard_scene_scope import scenes
    rows=[s for s in scenes(payload) if paragraph_id in (s.get('source_paragraph_ids') or ())]
    if len(rows)!=1:return None
    scene=rows[0];owned=set(scene['source_paragraph_ids']);locs=set(scene.get('location_refs') or ())
    units=payload.get('source_units') or []
    pos={u['paragraph_id']:i for i,u in enumerate(units)}
    if paragraph_id not in pos or not locs:return None
    anchors=sorted((pos[ref],index) for index,item in enumerate(candidate['segments'])
                   for shot in item['segment']['shots'] if shot.get('scene_ref') in locs
                   for ref in shot.get('source_paragraph_ids',[]) if ref in owned and ref in pos)
    point=pos[paragraph_id]
    prior=next((i for p,i in reversed(anchors) if p<point),None)
    after=next((i for p,i in anchors if p>point),None)
    matching=[i for i in (prior,after) if i is not None]
    if not matching or (len(matching)==2 and prior>after) or max(matching)-min(matching)>1:
        return None
    return min(matching),max(matching)+1


def _localized_dialogue_range(candidate, turns, issues, source_units):
    rows=candidate.get('segments',[])
    indexes=set()
    gaps=set()
    missing_actions=set()
    for issue in issues:
        index=issue.get('segment_index')
        if type(index) is int and 0<=index<len(rows):
            indexes.add(index)
        elif issue.get('code')=='MISSING_ACTION_ANCHOR':
            missing_actions.add(issue['paragraph_id'])
        elif not (issue.get('code')=='DIALOGUE_INCOMPLETE' and issue.get('missing_ranges')):
            return None
        indexes.update(row['segment_index'] for row in issue.get('previous_occurrences',[])
                       if type(row.get('segment_index')) is int and 0<=row['segment_index']<len(rows))
        for item in issue.get('missing_ranges',[]):
            if item.get('source_paragraph_id'):
                gaps.add(item['source_paragraph_id'])
    if gaps:
        indexes.update(index for index,row in enumerate(rows) if any(
            gaps.intersection(shot.get('source_paragraph_ids',()))
            for shot in row['segment']['shots']))
    if missing_actions:
        positions={row['paragraph_id']:n for n,row in enumerate(source_units)}
        anchors=sorted((positions[pid], index) for index,row in enumerate(rows)
                       for shot in row['segment']['shots'] for pid in shot.get('source_paragraph_ids',())
                       if pid in positions)
        for pid in missing_actions:
            if pid not in positions:return None
            point=positions[pid]
            left=next((index for pos,index in reversed(anchors) if pos<point),None)
            right=next((index for pos,index in anchors if pos>point),None)
            if left is None or right is None or left>right:
                return None
            indexes.update((left,right))
    if not indexes:
        return None
    start,end=min(indexes),max(indexes)+1
    if end-start==len(rows):
        return None
    expected=expected_range_dialogue_parts(candidate,turns,start,end)
    if expected is None:
        return None
    try:
        recorded=_canonical_dialogue_parts(rows[start:end])
    except ValueError:
        recorded=None
    if expected or recorded!=[]:
        return start,end,expected
    return None


def _action_sources(rows,payload):
    required={u['paragraph_id'] for u in payload.get('source_units',[]) if u.get('kind')=='action'
              and not u.get('analysis_only')}
    return {pid for row in rows for shot in row['segment']['shots']
            for pid in shot.get('source_paragraph_ids',[]) if pid in required}


def _capacity_scene_facts(rows):
    """A capacity split may redistribute locked visual facts across clips."""
    facts=set()
    for row in rows:
        for shot in row['segment']['shots']:
            scene=shot.get('scene_ref')
            facts.add((scene,'scene',None))
            if shot.get('scene_image_required'):
                facts.add((scene,'required_location',None))
            facts.update((scene,'prop',aid) for aid in shot.get('prop_refs',[]))
            facts.update((scene,'actor',v['binding_ref']) for v in shot.get('visible_characters',[]))
    return facts


def _check_capacity_split(before, after, original):
    from .video_reference_binding import budget_issues
    from .scene_look_integrity import resolve_locked_looks
    payload=original['payload']
    if _action_sources(before,payload)!=_action_sources(after,payload):
        raise ValueError('参考图超限返修必须保留原片段动作出处，不得挪用其他片段动作。')
    old={'segments':copy.deepcopy(before)}
    new={'segments':copy.deepcopy(after)}
    for candidate in (old,new):
        resolve_locked_looks(candidate,original)
    if _capacity_scene_facts(old['segments'])!=_capacity_scene_facts(new['segments']):
        raise ValueError('参考图超限返修必须保留原片段的场景、必需地点图、道具和人物造型绑定。')
    if budget_issues(new,original):
        raise ValueError('参考图超限返修后的每个片段仍须各自满足六图上限。')


def _range_action_sources(rows,start,end,payload):
    scoped=_action_sources(rows[start:end],payload)
    shared=scoped.intersection(_action_sources(rows[:start]+rows[end:],payload))
    beats=payload.get('required_action_clauses') or {}
    # A single beat already filmed outside the writable range need not be
    # replayed solely to repeat its paragraph ID. Multi-beat sources may span shots.
    return scoped-{pid for pid in shared if len(beats.get(pid,()))==1}


def build_range(original_request,candidate,start,end,expected,issues):
    """Repair only a source-bounded contiguous range; retain all other rows."""
    payload=original_request['payload'];rows=candidate['segments'];scope=rows[start:end]
    units=payload.get('source_units',[]);positions={u.get('paragraph_id'):i for i,u in enumerate(units)}
    anchors={p for item in scope for shot in item.get('segment',{}).get('shots',[]) for p in shot.get('source_paragraph_ids',[]) if p in positions}
    refs={p['turn_ref'] for p in expected}
    turns=[copy.deepcopy(t) for t in payload.get('required_dialogue',[]) if t.get('turn_ref') in refs]
    anchors.update(t.get('source_paragraph_id') for t in turns if t.get('source_paragraph_id') in positions)
    anchors.update(issue['paragraph_id'] for issue in issues if
                   issue.get('code')=='MISSING_ACTION_ANCHOR' and issue.get('paragraph_id') in positions)
    indexes=set()
    for anchor in anchors:
        i=positions[anchor];indexes.update(range(max(0,i-2),min(len(units),i+3)))
    if not indexes:raise ValueError('无法定位受影响分镜的原文范围。')
    selected={k:copy.deepcopy(v) for k,v in payload.items() if k not in ('source_units','required_dialogue')}
    selected.update(task='storyboard_range_repair',source_units=[copy.deepcopy(units[i]) for i in sorted(indexes)],
        required_dialogue=turns,expected_range_dialogue_parts=copy.deepcopy(expected),
        retained_action_paragraph_ids=sorted(_range_action_sources(rows,start,end,payload)),
        affected_segments=copy.deepcopy(scope),range_start_index=start,range_end_index=end,
        previous_end_state=copy.deepcopy(rows[start-1].get('segment',{}).get('end_state')) if start else None,
        previous_final_shot=_previous_final_shot(rows[start-1]) if start else None,
        next_segment=copy.deepcopy(rows[end]) if end<len(rows) else None,
        technical_issues=[copy.deepcopy(x) for x in issues if start<=x.get('segment_index',start)<end])
    schema=original_request['response_format']['json_schema']['schema'];item_schema=copy.deepcopy(schema['properties']['segments']['items'])
    shots=item_schema['properties']['segment']['properties'].get('shots',{})
    dialogue=shots.get('items',{}).get('properties',{}).get('dialogue')
    if dialogue and dialogue.get('items',{}).get('properties',{}).get('turn_ref'):
        if refs:
            dialogue['items']['properties']['turn_ref']={'type':'string','enum':sorted(refs)}
        else:
            dialogue['maxItems']=0
    output={'type':'object','properties':{'replacement':{'type':'array','items':item_schema,'minItems':1}},'required':['replacement'],'additionalProperties':False}
    system=('只修复affected_segments这一段连续范围；返回replacement替换该范围，前后其他片段不改。'
        '把expected_range_dialogue_parts当作唯一的有序交付清单，从第一项的起始字符开始。当前项必须接到它的part_end，'
        '才可写入下一项。已出现在候选中但排错位置的对白，移动到正确位置，只保留一次。'
        'source_units及前后状态是原文上下文，范围外对白不进入replacement。保留自然语速与动作所需时长；'
        '只有明确重复的内容才可删减。若自然时长不足可增加10秒片段。'
        'technical_issues中的MISSING_ACTION_ANCHOR明确列出漏排的原稿动作段落。将动作落实到本范围的实际镜头，再引用该段落编号。'
        '逐一保留retained_action_paragraph_ids已有动作及对应镜头出处。保留原剧情动作、人物身份、站位和已锁定资产，使用已发行编号，保持相邻场景连续。'
        +STORYBOARD_RULES+' '+MUSIC+' '+OVERLAYS+_scoped_directing_rules(original_request)+' 仅返回规定JSON。')
    return {'system':system,'payload':selected,'response_format':{'type':'json_schema','json_schema':{'name':'storyboard_range_repair','strict':True,'schema':output}},
        'patch_contract':RANGE_CONTRACT,'range_start_index':start,'range_end_index':end,'range_expected_parts':copy.deepcopy(expected),
        'candidate_before_patch':copy.deepcopy(candidate),'original_request':copy.deepcopy(original_request)}


def _build_append(original, candidate, issues):
    """Continue an intact leading receipt without exposing its accepted shots."""
    rows=candidate.get('segments',[])
    if not rows or not issues or any(i['code'] not in {'DIALOGUE_INCOMPLETE','MISSING_ACTION_ANCHOR'} for i in issues):
        return None
    payload=original['payload']
    # A virtual placeholder scopes the missing suffix; merge deletes only
    # this internal placeholder and never touches a received segment.
    placeholder={'segment':{'shots':[]}}
    basis={**candidate,'segments':rows+[placeholder]}
    start=len(rows)
    expected=expected_range_dialogue_parts(basis,payload.get('required_dialogue',[]),start,start+1)
    if expected is None:
        return None
    positions={u['paragraph_id']:i for i,u in enumerate(payload.get('source_units',[]))}
    anchors=[positions[pid] for item in rows for shot in item['segment']['shots']
             for pid in shot.get('source_paragraph_ids',[]) if pid in positions]
    if not anchors or any(positions.get(i.get('paragraph_id'),-1)<max(anchors)
                          for i in issues if i['code']=='MISSING_ACTION_ANCHOR'):
        return None
    patch=build_range(original,basis,start,start+1,expected,issues)
    patch['append_only']=True
    p=patch['payload']
    p.pop('affected_segments',None)
    p['retained_prefix_count']=start
    p['source_units']=[copy.deepcopy(u) for u in payload.get('source_units',[])
                       if positions[u['paragraph_id']]>=max(anchors) or
                       u['paragraph_id'] in {t.get('source_paragraph_id') for t in p['required_dialogue']}]
    patch['system']+= ('\n这是从完整前段继续，不替换任何已有片段。replacement只新增后续十秒段；'
                       '前段结尾仅用于接续，不能重演。逐项继续剩余对白和后续原稿动作。')
    return patch


def same_repair_scope(previous, current):
    """Recognize an automatic repair that would resend the same unresolved scope."""
    contract = current.get('patch_contract')
    from .storyboard_wire_ownership import choices_enabled, group_choices_enabled
    from .storyboard_scene_scope import enabled as scene_scope_enabled
    if scene_scope_enabled(current) and not scene_scope_enabled(previous):return False
    from .storyboard_locked_pacing import CROSS_SEGMENT_COUNTS, REMAINDER_KEY, enabled as locked_pacing
    if locked_pacing(current) and not locked_pacing(previous):return False
    if current.get(REMAINDER_KEY) and not previous.get(REMAINDER_KEY):return False
    if current.get(CROSS_SEGMENT_COUNTS) and not previous.get(CROSS_SEGMENT_COUNTS):return False
    if current.get('speech_count_feedback') and not previous.get('speech_count_feedback'):return False
    if ((choices_enabled(current) and not choices_enabled(previous))
            or (group_choices_enabled(current) and not group_choices_enabled(previous))):
        return False
    if contract in FIELD_PATCHES:
        scope_key='prop_field_scope' if contract==PROP_PATCH else 'cast_field_scope'
        return (previous.get('patch_contract')==contract
                and previous.get(scope_key)==current.get(scope_key)
                and previous.get('payload')==current.get('payload'))
    if contract not in (RANGE_CONTRACT, GENERAL_CONTRACT, FULL_DIALOGUE_CONTRACT) or previous.get('patch_contract') != contract:
        return False
    def scope(request):
        payload = request.get('payload', {})
        issues = payload.get('technical_issues') or request.get('timing_group_issues') or []
        keys = ('segment_index','shot_index','code','turn_ref','actual','expected','missing_ranges',
                'detail','paragraph_id','source_paragraph_ids')
        return (request.get('range_expected_parts'), request.get('affected_patch_indices'),
                request.get('range_start_index'), request.get('range_end_index'),request.get('timing_group_scope'),
                sorted({json.dumps({key:row.get(key) for key in keys if key in row}, sort_keys=True, ensure_ascii=False)
                        for row in issues if row.get('code')}))
    if current.get('timing_group_scope') and not previous.get('timing_group_scope'):
        # An already authorized retry can change the failed protocol once; do
        # not equate an old whole-episode packet to the new bounded packet.
        return False
    old, new = scope(previous), scope(current)
    if old == new and current.get('timing_group_scope'):
        prior = {g['start_index']: g for g in previous.get('payload', {}).get('timing_repair_groups', [])}
        for group in current.get('payload', {}).get('timing_repair_groups', []):
            before = prior.get(group['start_index'], {})
            if (set(group.get('reference_capacity_split_indices', [])) - set(before.get('reference_capacity_split_indices', []))
                    and group.get('minimum_replacement_segments', 1) > before.get('minimum_replacement_segments', 1)):
                return False
    return bool(new[-1]) and old == new


def locate_technical_error(candidate, payload, *, ordered_speech=False):
    """Locate checks already enforced by the whole-episode parser."""
    turns=payload.get('required_dialogue',[]);turn_index=0;offset=0
    speech = {}
    for issue in dialogue_timing_issues(candidate, turns, ordered_speech=ordered_speech):
        speech.setdefault(issue['segment_index'], issue['detail'])
    for index,item in enumerate(candidate.get('segments',[])):
        if index in speech:return index,speech[index]
        segment=item.get('segment',{});previous_end=0
        for shot_index,shot in enumerate(segment.get('shots',[])):
            start,end=shot.get('start'),shot.get('end')
            if type(start) not in (int,float) or type(end) not in (int,float) or not 0<=start<end<=10 or start!=previous_end:
                return index,f'镜头时间范围无效：片段{index+1}镜头{shot_index+1}为{start}–{end}秒，前一镜头结束于{previous_end}秒；每段须从0到10连续覆盖'
            previous_end=end
            for line in shot.get('dialogue',[]):
                if turn_index>=len(turns):return index,'对白超出原稿，存在重复或额外引用'
                expected=turns[turn_index];length=expected.get('char_length')
                if line.get('turn_ref')!=expected.get('turn_ref'):return index,'对白引用缺失、重复或顺序不符'
                a,b=line.get('part_start'),line.get('part_end')
                if type(a) is not int or type(b) is not int or type(length) is not int or a!=offset or not a<b<=length:
                    return index,'对白字符范围缺失、重复或无效'
                offset=b
                if offset==length:turn_index+=1;offset=0
        if previous_end!=10:return index,'镜头未连续覆盖完整10秒'
    units=payload.get('source_units',[]);positions={u.get('paragraph_id'):i for i,u in enumerate(units)}
    owners={}
    for index,item in enumerate(candidate.get('segments',[])):
        for shot in item.get('segment',{}).get('shots',[]):
            for ref in shot.get('source_paragraph_ids',[]):owners.setdefault(ref,set()).add(index)
    missing=[u.get('paragraph_id') for u in units if u.get('kind')=='action' and not u.get('analysis_only') and u.get('paragraph_id') not in owners]
    for ref in missing:
        pos=positions[ref]
        before=next((owners[units[i].get('paragraph_id')] for i in range(pos-1,-1,-1) if units[i].get('paragraph_id') in owners),set())
        after=next((owners[units[i].get('paragraph_id')] for i in range(pos+1,len(units)) if units[i].get('paragraph_id') in owners),set())
        common=before & after
        if len(common)==1:return next(iter(common)),'分镜缺少动作来源：'+ref
    return None


def _lock_timing_delivery(request):
    request['lock_timing_delivery'] = True
    request['system'] += (' 本次仅修时间。保留每一段原对白的delivery、可选speaker_choice、addressee_ref及年龄、性别和声音证据；'
                          '不能以改为仅画面、改变说话者或变更声音来源来消除时间问题。')
    return request


def _diagnostic_candidate(candidate):
    """Keep readable values and original indices when a known schema error exists."""
    def objects(value):
        return [item if isinstance(item, dict) else {} for item in value] if isinstance(value, list) else []

    def strings(value):
        return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []

    result = copy.deepcopy(candidate) if isinstance(candidate, dict) else {}
    if 'timing_adjustment_reason' in result and not isinstance(result['timing_adjustment_reason'], str):
        result.pop('timing_adjustment_reason')
    result['segments'] = objects(result.get('segments'))
    for row in result['segments']:
        segment = row.get('segment', row)
        if not isinstance(segment, dict):
            segment = {}
        row['segment'] = dict(segment)
        row['segment']['shots'] = objects(segment.get('shots'))
        for shot in row['segment']['shots']:
            for field in ('source_paragraph_ids', 'prop_refs'):
                shot[field] = strings(shot.get(field))
            for field in ('scene_ref', 'director_plan'):
                if not isinstance(shot.get(field), str):
                    shot.pop(field, None)
            shot['visible_characters'] = [binding for binding in objects(shot.get('visible_characters'))
                                          if isinstance(binding.get('binding_ref'), str)]
            shot['dialogue'] = objects(shot.get('dialogue'))
            for line in shot['dialogue']:
                for field in ('turn_ref', 'addressee_ref'):
                    if not isinstance(line.get(field), str):
                        line.pop(field, None)
    return result


def refresh_repair_identity(request):
    """Send retained directions under the same identity contract as fresh plans."""
    from .shot_identity import POLICY, INSTRUCTION, SOURCE_VISUAL_GROUP_RULE, authoring_text, source_visual_groups
    from .storyboard_cut_points import ORDERED_SPEECH
    payload = request.get('payload', {})
    if payload.get('shot_identity_policy') != POLICY:
        return
    system = request['system'].replace(ACTOR_INSTRUCTION, INSTRUCTION)
    system = _LEGACY_ACTOR_INSTRUCTION.sub(INSTRUCTION.lstrip('\n'), system)
    visual_groups = source_visual_groups(payload)
    if visual_groups:
        payload['source_visual_groups_by_scene'] = visual_groups
        if SOURCE_VISUAL_GROUP_RULE not in system:
            system += SOURCE_VISUAL_GROUP_RULE
    if request.get(ORDERED_SPEECH):
        system = re.sub(r'(?:片段内对白时间属于其镜头|对白时间落在所属镜头内|对白处于所属镜头内)[，；。]?',
                        '对白按原稿顺序接续，具体开口与收音由视频模型安排。', system)
    request['system'] = system
    def authoring_context(value):
        if isinstance(value, dict):
            if isinstance(value.get('director_plan'), str):
                value['director_plan'] = authoring_text(value['director_plan'], payload)
            for child in value.values():
                authoring_context(child)
        elif isinstance(value, list):
            for child in value:
                authoring_context(child)
    for key in ('candidate','candidate_segment','affected_segments','previous_final_shot',
                'next_segment','zero_duration_shot','preceding_segment'):
        authoring_context(payload.get(key))


def _limit_range_speech_context(request):
    if request.get('patch_contract') != RANGE_CONTRACT:
        return
    payload = request['payload']
    refs = {part['turn_ref'] for part in payload.get('expected_range_dialogue_parts', [])}
    allowed_source = {t.get('source_paragraph_id') for t in payload.get('required_dialogue', [])
                      if t.get('turn_ref') in refs}
    payload['source_units'] = [u for u in payload.get('source_units', [])
        if u.get('kind') not in ('dialogue','dialogue_continuation') or u['paragraph_id'] in allowed_source]
    if isinstance(payload.get('dialogue_continuation_order'), list):
        payload['dialogue_continuation_order'] = [row for row in payload['dialogue_continuation_order']
                                                   if row.get('turn_ref') in refs]

    def continuity_copy(value):
        if isinstance(value, dict):
            return {k:continuity_copy(v) for k,v in value.items() if k != 'dialogue'}
        if isinstance(value, list):
            return [continuity_copy(v) for v in value]
        return value

    for key in ('previous_final_shot','next_segment'):
        if key in payload:
            payload[key] = continuity_copy(payload[key])
    request['system'] += ('\n范围前后的镜头仅作无对白的场面衔接。不得在本段重排或重复范围外的对白。')


def _repair_pacing_budget(parts, turns):
    # Use the exact locked part list, not just the offending shots. A .35s
    # tolerance is the same margin already used by the ordered shot check.
    _,_,secs=_ordered_speech_estimate(parts,turns)
    return {'spoken_seconds_floor':round(secs,2),
            'minimum_replacement_segments':max(1,math.ceil((secs-.35)/10))}


def _disjoint_dialogue_repair(original, candidate, diagnostic, issues):
    payload=original['payload']
    rows=candidate['segments']
    indices={issue['segment_index'] for issue in issues if type(issue.get('segment_index')) is int}
    previous={pos['segment_index'] for issue in issues for pos in issue.get('previous_occurrences',[])}
    resolved=[]
    for issue in issues:
        if issue['code']=='MISSING_ACTION_ANCHOR':
            scope=_action_repair_range(candidate,payload,issue['paragraph_id'])
            if scope is None:
                return None
            indices.update(range(*scope))
            issue={**issue,'segment_index':scope[0]}
        resolved.append(issue)
    missing={part['source_paragraph_id'] for issue in issues for part in issue.get('missing_ranges',[])
             if part.get('source_paragraph_id')}
    indices.update(index for index,row in enumerate(rows) if any(
        missing.intersection(shot.get('source_paragraph_ids',())) for shot in row['segment']['shots']))
    turns=payload.get('required_dialogue',[])
    # The earlier occurrence can be correct. Preserve it when the untouched
    # spans still prove the complete episode order on both sides of every edit.
    for affected in (indices,indices | previous):
        windows=[]
        for index in sorted(affected):
            if windows and windows[-1][1]==index:
                windows[-1][1]+=1
            else:
                windows.append([index,index+1])
        if not windows or len(affected)>=len(rows):
            continue
        expected=_expected_dialogue_windows(diagnostic,turns,windows)
        if expected is not None:
            break
    else:
        return None
    if len(windows)==1:
        start,end=windows[0]
        return build_range(original,candidate,start,end,expected[0],resolved)
    from .storyboard_locked_pacing import range_locked_parts
    by_turn={turn['turn_ref']:turn for turn in turns}
    parts=[]
    conflicts={issue.get('turn_ref') for issue in issues if issue['code']=='INCONSISTENT_ADDRESSEE'}
    for (start,end),required in zip(windows,expected):
        if any(part['turn_ref'] in conflicts for part in required):
            return None

        group=range_locked_parts(payload,rows,start,end,required)
        covered={pid for row in rows[start:end] for shot in row['segment']['shots']
                 for pid in shot.get('source_paragraph_ids',[])}
        # Omitted speech must have a source paragraph in its own window.
        if group is None or any(
                by_turn[part['turn_ref']].get('source_paragraph_id') in missing-covered for part in group):
            return None
        parts.append(group)
        for issue in issues:
            if issue['code'] != 'DIALOGUE_INCOMPLETE':
                continue
            gaps=[]
            for gap in issue.get('missing_ranges',[]):
                for part in required:
                    if gap['turn_ref']!=part['turn_ref']:
                        continue
                    left=max(gap['part_start'],part['part_start'])
                    right=min(gap['part_end'],part['part_end'])
                    if left<right:
                        gaps.append({**gap,'part_start':left,'part_end':right})
            if gaps:
                resolved.append({**issue,'segment_index':start,'missing_ranges':gaps})
    request=build_general(original,candidate,'独立片段的对白遗漏、顺序或时长问题',sorted(affected),resolved)
    request['dialogue_groups_repair']=True
    request['pending_dialogue_windows']=parts
    return request


def _timing_wire_scope(request, original):
    """Send only owned source intervals; the complete candidate is local state."""
    payload = request['payload']
    if request.get('timing_patch_policy') != 'contiguous_range_v2':
        return
    issues = payload.get('technical_issues') or []
    new_dialogue = request.pop('pending_dialogue_windows', None)
    if new_dialogue is None and not any(row.get('code') in ('COMPRESSED_DIALOGUE','INVALID_SEGMENT_CUTS','VIDEO_REQUIRED_IMAGE_CAPACITY',
                                  'SCENE_CAST_REFERENCE','SCENE_LOOK_REFERENCE','SCENE_SCOPE_REFERENCE','MISSING_ACTION_ANCHOR') for row in issues):
        return
    rows = request['candidate_before_patch']['segments']
    turns = original['payload'].get('required_dialogue', [])
    source = original['payload'].get('source_units', [])
    by_turn = {t['turn_ref']: t for t in turns}
    indices = sorted(set(request['timing_patch_indices']))
    from .video_reference_binding import budget_issues
    capacity_indices = {i['segment_index'] for i in budget_issues(
        request['candidate_before_patch'], original)}
    # A verified reference-only problem gets its own replace-one operation.
    # Do not break an explicitly issued cross-segment dialogue group.
    isolated_capacity = capacity_indices - {
        i.get('segment_index') for i in issues if i['code']!='VIDEO_REQUIRED_IMAGE_CAPACITY'
    } if new_dialogue is None else set()
    ranges = []
    for index in indices:
        if (ranges and index == ranges[-1][1] and index not in isolated_capacity
                and index-1 not in isolated_capacity):
            ranges[-1][1] += 1
        else:
            ranges.append([index, index + 1])
    allowed = set()
    all_sources = set()
    groups = []
    canonical_fields = ('turn_ref', 'part_start', 'part_end', 'delivery', 'speaker_choice',
                        'voice_stage', 'voice_gender', 'voice_evidence_ref', 'addressee_ref')
    for group_index,(start,end) in enumerate(ranges):
        parts = new_dialogue[group_index] if new_dialogue is not None else [
            dict(zip(canonical_fields,values)) for values in _canonical_dialogue_parts(rows[start:end],lock_delivery=True)]
        refs = {row['turn_ref'] for row in parts}
        ids = {pid for row in rows[start:end] for shot in row['segment']['shots']
               for pid in shot.get('source_paragraph_ids', [])}
        selected_issues = [i for i in issues if type(i.get('segment_index')) is int
                           and start <= i['segment_index'] < end]
        for issue in issues:
            if issue.get('code') != 'MISSING_ACTION_ANCHOR':
                continue
            declared=issue.get('segment_index')
            if type(declared) is int and start<=declared<end:
                ids.add(issue['paragraph_id'])
                continue
            location = _localized_dialogue_range(request['candidate_before_patch'], turns, [issue], source)
            if location and start <= location[0] and location[1] <= end:
                ids.add(issue['paragraph_id'])
                if issue not in selected_issues:selected_issues.append(issue)
        ids.update(by_turn[ref].get('source_paragraph_id') for ref in refs if ref in by_turn)
        all_sources.update(ids)
        allowed.update(refs)
        distinct_scene_rows = {(scene.get('scene_id') or '') for scene in
            ((payload.get('formal_scene_relationships') or {}).get('episode') or {}).get('scenes', [])
            if ids.intersection(scene.get('source_paragraph_ids') or ())}
        groups.append({'start_index': start, 'replace_count': end-start,
                       'segments': copy.deepcopy(rows[start:end]), 'locked_dialogue_parts': parts,
                       'source_paragraph_ids': [u['paragraph_id'] for u in source if u['paragraph_id'] in ids],
                       'scene_ids': sorted(distinct_scene_rows - {''}),
                       'issues': selected_issues,
                       'incoming_state': copy.deepcopy(rows[start-1]['segment'].get('end_state')) if start else None})
        if owned_wire(original):
            groups[-1].update(_repair_pacing_budget(parts,by_turn))
        over_capacity = sorted(i for i in capacity_indices if start <= i < end)
        if over_capacity:
            groups[-1]['reference_capacity_split_indices'] = over_capacity
            groups[-1]['minimum_replacement_segments'] = max(
                end-start+len(over_capacity), groups[-1].get('minimum_replacement_segments', 1))
        if end==start+1 and start in isolated_capacity:
            groups[-1]['capacity_only'] = True
    # Keep scene/cast/prop rules, but no unrelated dialogue text or candidate
    # shots. Only the source lines used by a group (plus their scene headings)
    # are delivered to the provider.
    scene_ids = {sid for group in groups for sid in group['scene_ids']}
    relation = ((payload.get('formal_scene_relationships') or {}).get('episode') or {})
    if scene_ids:
        for scene in relation.get('scenes', []):
            if scene.get('scene_id') in scene_ids:
                all_sources.update(u['paragraph_id'] for u in source if u.get('kind') == 'scene'
                                   and u['paragraph_id'] in (scene.get('source_paragraph_ids') or ()))
    payload['source_units'] = [u for u in payload.get('source_units', []) if u['paragraph_id'] in all_sources]
    payload['required_dialogue'] = [t for t in payload.get('required_dialogue', []) if t['turn_ref'] in allowed]
    for field in ('candidate','locked_dialogue_parts_by_segment','technical_issues'):
        payload.pop(field, None)
    if isinstance(payload.get('dialogue_continuation_order'), list):
        payload['dialogue_continuation_order'] = [t for t in payload['dialogue_continuation_order']
                                                   if t.get('turn_ref') in allowed]
    payload['timing_repair_groups']=groups
    request['timing_group_scope']=ranges
    request['timing_group_issues']=copy.deepcopy(issues)
    ops=request['response_format']['json_schema']['schema']['properties']['operations']
    ops.update(minItems=len(ranges), maxItems=len(ranges))
    props=ops['items']['properties']
    props['start_index']={'type':'integer','enum':[start for start,_ in ranges]}
    props['delete_count']={'type':'integer','enum':sorted({end-start for start,end in ranges})}
    # The item schema is shared by every operation. Raise its lower bound only
    # when each group independently needs it; per-group budgets remain local.
    if groups:
        replacement = props['replacement']
        replacement['minItems'] = max(min(g.get('minimum_replacement_segments',1) for g in groups),
                                      replacement.get('minItems', 0))
    # The merge still checks per-group exact character ranges and delivery.
    def issue_turns(node):
        if isinstance(node, dict):
            fields=node.get('properties', {})
            if {'turn_ref','part_start','part_end'} <= fields.keys():
                fields['turn_ref']={'type':'string','enum':sorted(allowed)} if allowed else fields['turn_ref']
            for value in node.values():
                issue_turns(value)
        elif isinstance(node, list):
            for value in node:
                issue_turns(value)
    issue_turns(ops)
    request['system'] = (
        '只给timing_repair_groups列出的范围返修；不存在供你复制的整集候选。每组返回一个operations项，'
        'start_index与组一致，delete_count等于replace_count。segments只包含本组待替换片段；'
        'incoming_state只供站位、动作和场景衔接，不能当对白或剧情重新演一遍。每组严格按自己的'
        'locked_dialogue_parts逐项交付：只允许使用本组列出的turn_ref和半开字符范围，按原顺序，'
        '可以在自然停顿拆分范围，禁止引用其他组或范围外字符；保留说话人、受话人和发声方式。'
        '用source_paragraph_ids索引对应source_units，保留原有动作；issues中MISSING_ACTION_ANCHOR'
        '写到该组实际镜头。能只调切点就不增加段；若对白加动作在十秒内放不下，'
        '在自然停顿处增加十秒段，不能加速、漏接、重复或返回空操作。'
        'segments_needing_more_than_ten_seconds已经标出仅对白就超过十秒的段，不能只改原段切点。'
        '先逐段检查这些旧分配，给其连续对白增加十秒段，不能用增加无对白的片段来抵消其他段的对白过密。'
        '本组minimum_replacement_segments如有提供，是按该组全部对白估算的最少替换段数；不能只算报错镜头。'
        'reference_capacity_split_indices列出的旧段经去重及可降级复核后仍超限，必须拆开；'
        '每个返修后的段均须按实际镜头检查必需图，不能超过容量。其他段无需因此扩张。'
        'VIDEO_REQUIRED_IMAGE_CAPACITY先由工作台将符合条件的道具图转文字，然后按非固定匿名背景、普通配角、重要配角的顺序取舍。'
        'capacity_only组已用尽可用的文字替代，只按自然动作或语句边界拆分这一个十秒段。保留原动作出处，以及同场原有的必需地点、道具及人物和造型绑定。'
        'root_fields原样返回locked_root_fields；只返回一次约定JSON。'
        + STORYBOARD_RULES + ' ' + MUSIC + ' ' + OVERLAYS + _scoped_directing_rules(original)
    )
    if new_dialogue is not None:
        request['system'] += ('本次组内对白清单已按原稿补齐遗漏并恢复顺序。以该清单安排镜头，'
                              '旧候选对白仅供诊断，不能照抄旧分配。')
    payload['locked_root_fields'] = {k:copy.deepcopy(v) for k,v in request['candidate_before_patch'].items()
                                     if k!='segments'}


def _isolate_misplaced_voice(original,packet):
    """A foreign VO must not expand one scene's repair into an episode rewrite.
    Restore a unique omitted on-camera turn from its own explicit paragraph
    and visible speaker, then require a bounded repair covering the original VO.
    """
    from .storyboard_locked_pacing import range_locked_parts
    p=original['payload']; turns=p.get('required_dialogue',[])
    scenes=p.get('source_scene_roster',[])
    if len(scenes)<2:return
    candidate=copy.deepcopy(packet['candidate_before_patch'])
    rows=candidate['segments']
    if len(rows)<2:return
    by_ref={t['turn_ref']:t for t in turns}
    actors={b['binding_ref']:b.get('person_ref') for b in p.get('visual_binding_directory',[])}
    shots=[(i,s) for i,row in enumerate(rows) for s in row['segment']['shots']]
    refs=[d.get('turn_ref') for _,s in shots for d in s.get('dialogue',[])]
    missing=[t for t in turns if t['turn_ref'] not in refs]
    if len(missing)!=1:return
    new=missing[0];pid=new.get('source_paragraph_id');speaker=new.get('speaker_ref')
    if not pid or not speaker or new.get('voice_mode')!='spoken' or new.get('speaker_choices'):return
    hits=[(i,s) for i,s in shots if pid in s.get('source_paragraph_ids',[])]
    if len(hits)!=1:return
    i,s=hits[0]
    if len(s['dialogue'])!=1 or speaker not in {actors.get(b.get('binding_ref')) for b in s.get('visible_characters',[])}:return
    line=s['dialogue'][0];old=by_ref.get(line['turn_ref'])
    if (not old or old.get('voice_mode')!='off_screen' or not old.get('speaker')
            or not old.get('source_paragraph_id') or old.get('speaker_ref')==speaker
            or refs.count(old['turn_ref'])!=1 or line.get('part_start')!=0
            or line.get('part_end')!=len(old['text']) or line.get('addressee_ref')):return
    ids=set(s['source_paragraph_ids'])
    local=[set(sc['source_paragraph_ids']) for sc in scenes if pid in sc.get('source_paragraph_ids',[])]
    if (len(local)!=1 or not ids.issubset(local[0]) or old['source_paragraph_id'] in local[0]
            or [t for t in turns if t.get('source_paragraph_id') in ids]!=[new]):return
    # Only a standalone source annotation can be removed. Never remove
    # action prose, screen text or a second character's performance.
    note=r'(?<=[；。])声音来自(?:现场的)?'+re.escape(old['speaker'])+r'（画外音）(?:，不把声源呈现为[\u4e00-\u9fff]{1,8}人物)?。'
    plan,n=re.subn(note,'',s.get('director_plan',''))
    if n!=1 or old['speaker'] in plan or not re.search(
            re.escape('PERSON('+speaker+')')+r'(?:(?!PERSON\()[^；。]){0,40}(?:怒斥|喊话|喊道|开口|说话|质问|答道)',plan):return
    part={'turn_ref':new['turn_ref'],'part_start':0,'part_end':len(new['text'])}
    lines=range_locked_parts(p,rows,i,i+1,[part])
    if not lines or len(lines)!=1 or lines[0].get('delivery')!='source':return
    s['dialogue']=[{k:v for k,v in lines[0].items() if v is not None or k=='addressee_ref'}]
    s['director_plan']=plan
    result=_build(original,json.dumps(candidate,ensure_ascii=False),bounded=True)
    if (result.get('patch_contract')==RANGE_CONTRACT and bounded_repair(result)
            and not result['range_start_index']<=i<result['range_end_index']
            and any(part['turn_ref']==old['turn_ref'] for part in result['range_expected_parts'])):
        result['source_voice_realignment']={'segment_index':i,'restored':new['turn_ref'],'returned_to_scope':old['turn_ref']}
        return result


def build(original_request, candidate_raw, technical_error=None, *, tail_only=False, bounded=False, truncated=False):
    from .shot_count_policy import current_text, current_format
    from .storyboard_cut_points import KEY as CUT_POINTS, ORDERED_SPEECH, INLINE_CUTS, use_current
    from .storyboard_prompt_contract import SEGMENT_CLOCK
    from .storyboard_input_projection import (apply_scene_reference_instruction, fill_retained_scene_bindings,
                                              constrain_storyboard_prop_schema)
    request = _build(original_request, candidate_raw, technical_error, tail_only=tail_only, bounded=bounded,truncated=truncated)
    if (bounded and not tail_only and not truncated and original_request.get(ORDERED_SPEECH)
            and request.get('patch_contract')==FULL_DIALOGUE_CONTRACT):
        request=_isolate_misplaced_voice(original_request,request) or request
    if request.get('patch_contract') in FIELD_PATCHES:
        return request
    if owned_wire(original_request):
        mark_wire(request)
    if original_request.get(ORDERED_SPEECH) or any(i['code']=='VIDEO_REQUIRED_IMAGE_CAPACITY'
            for i in request['payload'].get('technical_issues',[])):
        _timing_wire_scope(request, original_request)
    if original_request.get(ORDERED_SPEECH):
        _limit_range_speech_context(request)
        if owned_wire(original_request) and request.get('patch_contract')==RANGE_CONTRACT:
            p=request['payload']; rows=request['candidate_before_patch']['segments']
            start,end=request['range_start_index'],request['range_end_index']
            before=request['range_expected_parts']
            p['range_pacing_budget']=_repair_pacing_budget(before,{t['turn_ref']:t for t in p.get('required_dialogue',[])})
            request['system']+='\nrange_pacing_budget按范围全部对白计算，不少于minimum_replacement_segments，给动作与停顿留时间。'
    refresh_repair_identity(request)
    if request['payload'].get('required_action_clauses'):
        request['system']+='\n分镜动作可改述，按原稿含义及段落编号审核。对白逐字保留。'
    fill_retained_scene_bindings(request['payload'])
    request['system'] = current_text(apply_scene_reference_instruction(request['system'], request['payload']))
    if SEGMENT_CLOCK not in request['system']:
        request['system'] += '\n'+SEGMENT_CLOCK
    # Reuse the topology promised by a frozen request. A valid legacy single-shot
    # segment must remain repairable under its own accepted schema.
    original_schema=original_request['response_format']['json_schema']['schema']
    item=original_schema.get('properties',{}).get('segments',{}).get('items',{})
    original_shots=item.get('properties',{}).get('segment',{}).get('properties',{}).get('shots',{})
    if original_shots.get('minItems', 0) >= 2:
        request['response_format'] = current_format(request['response_format'])
    request[CUT_POINTS] = True
    if original_request.get(INLINE_CUTS):
        use_current(request)
    elif original_request.get(ORDERED_SPEECH):
        request[ORDERED_SPEECH] = True
    if request.get('lock_timing_delivery'):
        request['system'] += ('\n仅调整对白时长和镜头安排时，受话人、说话人及音色都已锁定。'
                              '保留原有addressee_ref，包括null；不要根据调整后的镜头重新指派受话人。')
    if request['patch_contract'] in (RANGE_CONTRACT, GENERAL_CONTRACT) and any(
        issue['code'] == 'COMPRESSED_DIALOGUE' for issue in request['payload'].get('technical_issues', [])
    ):
        request['system'] += (
            '\n对白过密先在受影响的十秒段内重新分配切点，留出正常语速、停顿和原动作。'
            '可以切到听者闭口反应或空镜，原说话人的声音保持连续。'
            '整段确实放不下才新增固定十秒段。优先在完整句末、完整分句或自然意群停顿处接续，'
            '保持同一说话人、音色与发声方式，从原文下一个字符继续。不得加速、漏字、重复或挪用范围外对白。'
        )
    from .shot_count_policy import TARGET
    if TARGET not in request['system']:
        request['system'] += '\n'+TARGET
    constrain_storyboard_prop_schema(request['payload'], request['response_format'])
    from .storyboard_locked_pacing import install
    if request['patch_contract']==RANGE_CONTRACT:
        required={p['turn_ref'] for p in request['range_expected_parts']}
        if any(i['code']=='INCONSISTENT_ADDRESSEE' and i.get('turn_ref') in required
               for i in request['payload'].get('technical_issues',[])):
            return request
    return install(request)


def _truncated_suffix(original,candidate,issues):
    # A genuinely truncated stream may also contain a mistake earlier in
    # the received prefix. Preserve only the prefix proven complete and
    # in order, then repair its unsafe suffix plus the not-received ending.
    rows=candidate.get('segments',[])
    if not rows:return None
    if any(i.get('code') in ('INVALID_STRUCTURE','SHOT_IDENTITY_CONFLICT')
           and type(i.get('segment_index')) is not int for i in issues):
        return None
    payload=original['payload']
    units=payload.get('source_units',[])
    positions={u['paragraph_id']:i for i,u in enumerate(units)}
    def anchors(row):
        return [positions[x] for s in row.get('segment',{}).get('shots',[])
                for x in s.get('source_paragraph_ids',[]) if x in positions]
    concrete=[i['segment_index'] for i in issues if type(i.get('segment_index')) is int
              and 0<=i['segment_index']<len(rows)]
    missing=[positions[i['paragraph_id']] for i in issues
             if i.get('code')=='MISSING_ACTION_ANCHOR' and i.get('paragraph_id') in positions]
    for pos in missing:
        n=next((n for n,row in enumerate(rows) if max(anchors(row),default=-1)>=pos),None)
        if n is not None:concrete.append(n)
    if not concrete:return _build_append(original,candidate,issues)
    start=min(concrete)
    if start<1:return None
    basis={**candidate,'segments':rows+[{'segment':{'shots':[]}}]}
    end=len(rows)+1
    expected=expected_range_dialogue_parts(basis,payload['required_dialogue'],start,end)
    kept=[a for row in rows[:start] for a in anchors(row)]
    affected=[a for row in rows[start:] for a in anchors(row)]
    turns={turn['turn_ref']:turn for turn in payload['required_dialogue']}
    affected.extend(positions[turns[t['turn_ref']]['source_paragraph_id']] for t in expected or ()
                    if turns[t['turn_ref']].get('source_paragraph_id') in positions)
    if expected is None or not kept or not affected or any(n<min(affected) for n in missing):
        return None
    patch=build_range(original,basis,start,end,expected,issues)
    p=patch['payload']
    affected_segments=copy.deepcopy(rows[start:])
    p['affected_segments']=affected_segments
    p['retained_prefix_count']=start
    lo=max(0,min(affected)-2)
    p['source_units']=copy.deepcopy(units[lo:])
    p['source_missing_after_stream']=True
    patch['truncated_suffix_repair']=True
    patch['system']+= ('\n原响应中断，前 '+str(start)+' 段已锁定不发回。'
        'replacement只修仍有问题的已收片段并续拍缺失结尾。先完成列表内原对白，再落实source_units余下动作。'
        'source_units含前文语境，严禁重演锁定前段。')
    return patch


def _build(original_request, candidate_raw, technical_error=None, *, tail_only=False, bounded=False, truncated=False, diagnostics_only=False):
    from storyboard_v4_wire import _check
    from .dialogue_boundaries import issues as boundary_issues
    from .screenplay_timing import check as check_screenplay_timing
    from .shot_identity import compile_plan

    try:
        candidate, _ = decode_response(candidate_raw)
    except json.JSONDecodeError:
        candidate = retained_prefix(candidate_raw)
        truncated=True
    from .storyboard_cut_points import invalid_segment_cuts, materialize, ORDERED_SPEECH, INLINE_CUTS
    # Scope repairs against the same normalized shape as the initial parse.
    # Otherwise valid wire envelopes look like whole-episode schema failures.
    from .storyboard_reply_shape import normalize as normalize_shape
    normalize_shape(candidate, original_request)
    cut_issues = invalid_segment_cuts(candidate) if original_request.get(INLINE_CUTS) else []
    cut_indices = {issue['segment_index'] for issue in cut_issues}
    materialize(candidate, original_request, strict=False)
    expand_owned(candidate, original_request, strict=False)
    ordered_speech = original_request.get(ORDERED_SPEECH, False)
    payload = original_request['payload']
    turns = payload.get('required_dialogue', [])
    if ordered_speech:
        deduplicate_audible_runs(candidate, turns)
    schema = original_request['response_format']['json_schema']['schema']
    structure_issues = []
    shape_probe = candidate
    if cut_indices:
        shape_probe = copy.deepcopy(candidate)
        for index in cut_indices:
            segment = shape_probe['segments'][index]['segment']
            # Check unrelated fields without claiming invalid cuts are usable.
            if isinstance(segment.get('shots'), list):
                segment.pop('cut_points', None)
                for shot in segment['shots']:
                    if isinstance(shot, dict):
                        shot.update(start=0, end=10)
    try:
        _check(shape_probe, schema)
    except ValueError as exc:
        error = str(exc)
        match = re.match(r'^\$\.segments\[(\d+)\]', error)
        scope = {'segment_index':int(match.group(1))} if match else {}
        structure_issues.append({'code':'INVALID_STRUCTURE', 'detail':error, **scope})
        diagnostic = _diagnostic_candidate(candidate)
    else:
        if ordered_speech:
            rebalance_dialogue_cuts(candidate, turns)
        from .storyboard_transitions import classify, link
        payload=classify(payload)
        if payload is not original_request['payload']:
            original_request={**original_request,'payload':payload}
            link(candidate,payload,apply=True)
        from .source_content import discard_redundant_markers, bind_listeners
        discard_redundant_markers(candidate,payload)
        bind_listeners(candidate,payload)
        diagnostic = copy.deepcopy(candidate)

    from .source_content import action_issues
    content_issues = action_issues(candidate, payload) if not structure_issues else []
    identity_issues = []
    from .scene_look_integrity import resolve_locked_looks
    try:
        resolve_locked_looks(diagnostic, original_request)
        compile_plan(diagnostic, original_request, issues=identity_issues)
    except ValueError as exc:
        identity_issues.append({'code':'SHOT_IDENTITY_CONFLICT', 'detail':str(exc)})

    speech_issues = dialogue_issues(diagnostic, turns)
    speech_issues += dialogue_identity_issues(diagnostic, payload)
    speech_issues += boundary_issues(diagnostic, payload)
    speech_timing = dialogue_timing_issues(diagnostic, turns, ordered_speech=ordered_speech)
    shot_timing = cut_issues + [i for i in shot_timing_issues(diagnostic) if i['segment_index'] not in cut_indices]
    from .storyboard_source_bindings import normalize_explicit_offscreen, normalize_visible_anonymous_group
    normalize_explicit_offscreen(diagnostic, original_request)
    normalize_visible_anonymous_group(diagnostic, original_request)
    from .scene_reference_integrity import inherit_scene_time
    inherit_scene_time(diagnostic, original_request)
    references = independent_reference_issues(diagnostic, original_request)
    bindings = actor_issues(diagnostic, original_request)
    source_timing = []
    rows = candidate.get('segments') if isinstance(candidate, dict) else None
    if isinstance(rows, list) and all(
            isinstance(row, dict) and isinstance(row.get('segment', row), dict)
            and type(row.get('segment', row).get('duration')) in (int, float) for row in rows):
        try:
            check_screenplay_timing(diagnostic, original_request)
        except ValueError as exc:
            source_timing.append({'code':'SCREENPLAY_TIMING', 'detail':str(exc)})

    all_issues = content_issues + structure_issues + identity_issues + shot_timing + speech_issues + speech_timing + references + bindings + source_timing
    all_issues = list({json.dumps(row, sort_keys=True, ensure_ascii=False):row for row in all_issues}.values())
    if diagnostics_only:
        return diagnostic, all_issues
    if not (tail_only or truncated) and all_issues and all(
            issue['code']=='VIDEO_REQUIRED_IMAGE_CAPACITY' for issue in all_issues):
        affected=_affected_indices(candidate,all_issues)
        return _lock_timing_delivery(build_general(original_request,candidate,all_issues[0]['detail'],
            timing_indices=affected,issues=all_issues,affected_indices=affected))
    if bounded and not tail_only and not truncated and all_issues and all(
            issue['code'] in ('SHOT_IDENTITY_CONFLICT', 'VISIBLE_BINDING_WITHOUT_SHOT_EVIDENCE', 'MISSING_VISIBLE_BINDING',
                              'SCENE_CAST_REFERENCE', 'SCENE_LOOK_REFERENCE')
            and type(issue.get('segment_index')) is int and type(issue.get('shot_index')) is int for issue in all_issues):
        if owned_wire(original_request):
            cast_only = build_cast_fields(original_request, candidate, all_issues)
            if cast_only is not None:
                return cast_only
        if identity_issues:
            affected = _affected_indices(candidate, all_issues)
            if affected and len(affected) < len(candidate['segments']):
                return build_general(original_request, candidate, all_issues[0]['detail'],
                                     issues=all_issues, affected_indices=affected)
    if bounded and not tail_only:
        if truncated:
            continuation=_truncated_suffix(original_request,candidate,all_issues)
            if continuation is not None:
                return continuation
        # If distinct timing issues coexist with a provable dialogue gap,
        # don't have the dialogue repair redo all the clean middle segments.
        local_structure=all(type(issue.get('segment_index')) is int for issue in structure_issues)
        if (speech_issues and ordered_speech and owned_wire(original_request)
                and original_request.get('storyboard_group_speech_scope')=='R52_STORYBOARD_GROUP_SPEECH_SCOPE_V1'
                and all(i['code'] in ('DIALOGUE_COVERAGE_OR_ORDER','DIALOGUE_INCOMPLETE','COMPRESSED_DIALOGUE',
                                      'MISSING_ACTION_ANCHOR','INCONSISTENT_ADDRESSEE',
                                      'VISIBLE_BINDING_WITHOUT_SHOT_EVIDENCE','MISSING_VISIBLE_BINDING',
                                      'SHOT_IDENTITY_CONFLICT')
                        and (i['code'] in ('DIALOGUE_INCOMPLETE','MISSING_ACTION_ANCHOR') or type(i.get('segment_index')) is int)
                        for i in all_issues)):
            grouped=_disjoint_dialogue_repair(original_request,candidate,diagnostic,all_issues)
            if grouped is not None:
                return grouped
        if speech_issues and local_structure and not source_timing and not any(
                i['code']=='MISSING_ACTION_ANCHOR' for i in all_issues):
            # A malformed speech range inside a segment must not widen a
            # proven local repair into an entire episode.
            scope=_localized_dialogue_range(diagnostic, turns, speech_issues+structure_issues+speech_timing,payload.get('source_units',[]))
            if (scope and not any(type(i.get('segment_index')) is int and not scope[0]<=i['segment_index']<scope[1]
                                  for i in identity_issues+bindings+references)):
                start,end,expected=scope
                local=[i for i in all_issues if i in speech_issues or start<=i.get('segment_index',-1)<end]
                return build_range(original_request,candidate,start,end,expected,local)
        add=_build_append(original_request,candidate,all_issues)
        if add is not None:
            return add
        # Mixed in-scene references plus pacing use the same bounded
        # per-group replacement and retain nonadjacent successful segments.
        if speech_timing and not (speech_issues or structure_issues or source_timing) and all(
                type(i.get('segment_index')) is int for i in all_issues):
            affected=_affected_indices(candidate,all_issues)
            if affected and len(affected)<len(candidate['segments']):
                return _lock_timing_delivery(build_general(original_request,candidate,
                    speech_timing[0]['detail'],timing_indices=affected,issues=all_issues,affected_indices=affected))
    crowding_only = bool(all_issues) and all(issue['code'] == 'COMPRESSED_DIALOGUE' for issue in all_issues)
    if tail_only:
        scope = _tail_dialogue_scope(candidate, turns) if ordered_speech and all_issues and all(
            issue['code']=='DIALOGUE_INCOMPLETE' for issue in all_issues) else None
        if not scope:
            raise ValueError('回执无法证明缺口仅在末段，保留现有分镜。')
        index, expected = scope
        request = build_range(original_request,candidate,index,index+1,expected,all_issues)
        request['tail_dialogue_repair'] = True
        request['system'] += ('\n保留已锁定的全部前段，只替换最后一个不完整的片段。'
                              '逐条接完该范围对白，内心独白由原说话人闭口发声，完整说完后再按原稿收尾。'
                              '长句在自然停顿处跨十秒段接续，预留正常语速和原动作所需时长。')
        return request
    if content_issues and len(content_issues) == len(all_issues):
        affected = sorted({issue['segment_index'] for issue in content_issues})
        return build_general(original_request,candidate,content_issues[0]['detail'],
                             issues=content_issues,affected_indices=affected)
    missing_anchors = [issue for issue in all_issues if issue['code'] == 'MISSING_ACTION_ANCHOR']
    if speech_timing and missing_anchors and len(speech_timing) + len(missing_anchors) == len(all_issues):
        # An independent missing action may be much later than the crowded shot.
        # Keep the segments between those two problems outside the patch scope.
        action_scopes = [_localized_dialogue_range(candidate, turns, [issue], payload.get('source_units', []))
                         for issue in missing_anchors]
        if all(action_scopes):
            affected = sorted({issue['segment_index'] for issue in speech_timing} |
                              {index for start, end, _ in action_scopes for index in range(start, end)})
            request = build_general(original_request, candidate, speech_timing[0]['detail'],
                                    timing_indices=affected, issues=all_issues, affected_indices=affected)
            request['system'] += '按原稿顺序在对应镜头落实MISSING_ACTION_ANCHOR列出的动作，并引用该段落编号。'
            return _lock_timing_delivery(request)
    if missing_anchors and not (speech_issues or structure_issues or source_timing) and all(
            i['code']=='MISSING_ACTION_ANCHOR' or (type(i.get('segment_index')) is int and i['code'] in
               ('VIDEO_REQUIRED_IMAGE_CAPACITY','COMPRESSED_DIALOGUE','SCENE_PROP_REFERENCE','SCENE_CAST_REFERENCE',
                'SCENE_LOOK_REFERENCE','SCENE_SCOPE_REFERENCE','SCENE_REFERENCE')) for i in all_issues):
        localized={i['paragraph_id']:_action_repair_range(candidate,payload,i['paragraph_id']) for i in missing_anchors}
        if all(localized.values()):
            resolved=[{**i,'segment_index':localized[i['paragraph_id']][0]} if i['code']=='MISSING_ACTION_ANCHOR' else i
                      for i in all_issues]
            affected=sorted(set(_affected_indices(candidate,resolved))|
                            {index for start,end in localized.values() for index in range(start,end)})
            if affected and len(affected)<len(candidate['segments']):
                return _lock_timing_delivery(build_general(original_request,candidate,resolved[0]['detail'],
                    timing_indices=affected,issues=resolved,affected_indices=affected))
    if (speech_issues or bindings or identity_issues) and not (structure_issues or source_timing):
        scope=_localized_dialogue_range(candidate,turns,all_issues,payload.get('source_units',[]))
        if scope is not None:
            start,end,expected=scope
            return build_range(original_request,candidate,start,end,expected,all_issues)
    if structure_issues or source_timing:
        return build_full_dialogue(original_request, candidate, all_issues)
    if cut_indices and not (speech_issues or speech_timing) and all(
            type(i.get('segment_index')) is int for i in all_issues):
        affected = _affected_indices(candidate, all_issues)
        return _lock_timing_delivery(build_general(original_request, candidate, all_issues[0]['detail'],
                                                    timing_indices=affected, issues=all_issues,
                                                    affected_indices=affected))
    if original_request.get('scene_cast_reconciled') and all_issues and not crowding_only:
        affected=_affected_indices(candidate, all_issues)
        if affected:
            return build_general(original_request,candidate,technical_error or all_issues[0]['code'],
                                 issues=all_issues,affected_indices=affected)
    if all_issues and all(issue['code'] == 'SCENE_PROP_REFERENCE' for issue in all_issues):
        if owned_wire(original_request):
            return build_prop_fields(original_request,candidate,all_issues)
        # These references are not authorized by the repaired scene table.
        # Fix the shot's image link only; truth in the script remains intact.
        affected = sorted({row['segment_index'] for row in all_issues})
        result = build_general(original_request, candidate, all_issues[0]['detail'],
                               issues=all_issues, affected_indices=affected)
        result['reference_only_prop_patch'] = True
        result['system'] += (' 本次只修镜头的道具图引用：只选本场锁定且当镜确实出现的道具。'
                             '原有对白、动作、人物、场景和切点都保持不变；不要重写整场或删掉正确镜头。')
        ops=result['response_format']['json_schema']['schema']['properties']['operations']
        ops['minItems']=1
        fields=ops['items']['properties']
        fields['delete_count']={'type':'integer','enum':[1]}
        fields['replacement'].update(minItems=1,maxItems=1)
        return result
    if all_issues and all(issue['code'] in ('SCENE_CAST_REFERENCE','SCENE_LOOK_REFERENCE','SCENE_SCOPE_REFERENCE') for issue in all_issues):
        affected=_affected_indices(candidate,all_issues)
        if affected and len(affected)<len(candidate['segments']):
            return _lock_timing_delivery(build_general(original_request,candidate,all_issues[0]['detail'],
                timing_indices=affected,issues=all_issues,affected_indices=affected))
        return build_general(original_request,candidate,all_issues[0]['detail'],issues=all_issues,affected_indices=affected)

    located = locate_technical_error(candidate, payload, ordered_speech=ordered_speech)
    index, error = located if located else (None, technical_error or '没有可按片段定位的技术错误。')
    speech_timing_only = bool(speech_timing) and all(issue['code'] != 'MISSING_VOICE_EVIDENCE' for issue in speech_timing)
    missing_speaker = any(issue['code'] == 'MISSING_SPEAKER_BINDING' for issue in bindings)
    if speech_issues or missing_speaker or (not speech_timing_only and (speech_timing or '对白' in str(error))):
        return build_full_dialogue(original_request, candidate, all_issues)
    if references or bindings or identity_issues:
        return build_general(original_request, candidate, error, issues=all_issues)

    timing = shot_timing + speech_timing
    indices = sorted({issue['segment_index'] for issue in timing})
    if len(indices) == 1 and not crowding_only and silent_tail_index(candidate) is not None:
        from .shot_count_policy import MIN_SHOTS
        try:
            if len(candidate['segments'][indices[0]]['segment']['shots']) > MIN_SHOTS:
                return build_silent_tail(original_request, candidate, indices[0])
        except (ValueError, KeyError, TypeError):
            pass
    if indices:
        start, end = indices[0], indices[-1]+1
        if end-start != len(indices):
            request = build_general(original_request, candidate, error, indices, issues=all_issues)
            return _lock_timing_delivery(request)
        expected = expected_range_dialogue_parts(candidate, turns, start, end)
        if expected is not None:
            try:
                request = build_range(original_request, candidate, start, end, expected, all_issues)
                return _lock_timing_delivery(request) if speech_timing_only else request
            except (ValueError, KeyError, TypeError):
                pass
        return _lock_timing_delivery(build_general(original_request, candidate, error, indices, issues=all_issues))
    segments=candidate.get('segments') if isinstance(candidate,dict) else None
    if index is None or not isinstance(segments,list):return build_general(original_request,candidate,error)
    if index>=len(segments):raise ValueError('分镜片段编号无效。')
    item=segments[index];segment=item.get('segment',{}) if isinstance(item,dict) else {}
    shots=segment.get('shots',[]) if isinstance(segment,dict) else []
    anchors={pid for shot in shots if isinstance(shot,dict) for pid in shot.get('source_paragraph_ids',[]) if isinstance(pid,str)}
    payload=original_request['payload'];units=payload.get('source_units',[])
    positions={u.get('paragraph_id'):i for i,u in enumerate(units) if isinstance(u,dict)}
    if error.startswith('分镜缺少动作来源：'):
        missing=error.split('：',1)[1]
        if missing in positions:anchors.add(missing)
    if not anchors or not anchors.issubset(positions):return build_general(original_request,candidate,error)
    indexes=set()
    for anchor in anchors:
        i=positions[anchor];indexes.update(range(max(0,i-2),min(len(units),i+3)))
    refs={line.get('turn_ref') for shot in shots if isinstance(shot,dict) for line in shot.get('dialogue',[]) if isinstance(line,dict)}
    for turn in payload.get('required_dialogue',[]):
        if turn.get('turn_ref') in refs and turn.get('source_paragraph_id') in positions:
            i=positions[turn['source_paragraph_id']];indexes.update(range(max(0,i-2),min(len(units),i+3)))
    source=[copy.deepcopy(units[i]) for i in sorted(indexes)]
    source_ids={row.get('paragraph_id') for row in source}
    timing_only=error.startswith(('镜头时间范围无效','对白时间无效','镜头未连续覆盖'))
    dialogue_locked=timing_only or error.startswith(('对白年龄阶段的来源编号','分镜缺少动作来源：'))
    turns=[copy.deepcopy(t) for t in payload.get('required_dialogue',[]) if t.get('source_paragraph_id') in source_ids and (not dialogue_locked or t.get('turn_ref') in refs)]
    selected={k:copy.deepcopy(v) for k,v in payload.items() if k not in ('source_units','required_dialogue')}
    selected.update(task='storyboard_segment_repair',segment_index=index,candidate_segment=copy.deepcopy(item),
        source_units=source,required_dialogue=turns,technical_error=error,
        previous_end_state=copy.deepcopy(segments[index-1].get('segment',{}).get('end_state')) if index else None,
        previous_final_shot=_previous_final_shot(segments[index-1]) if index else None,
        next_segment=copy.deepcopy(segments[index+1]) if index+1<len(segments) else None)
    if dialogue_locked:
        selected['locked_dialogue_parts']=[{'turn_ref':line.get('turn_ref'),'part_start':line.get('part_start'),'part_end':line.get('part_end')} for shot in shots for line in shot.get('dialogue',[])]
    else:
        selected['previous_dialogue_parts']=[{'turn_ref':line.get('turn_ref'),'part_start':line.get('part_start'),'part_end':line.get('part_end')} for row in segments[:index] for shot in row.get('segment',{}).get('shots',[]) for line in shot.get('dialogue',[])]
        selected['following_dialogue_parts']=[{'turn_ref':line.get('turn_ref'),'part_start':line.get('part_start'),'part_end':line.get('part_end')} for row in segments[index+1:] for shot in row.get('segment',{}).get('shots',[]) for line in shot.get('dialogue',[])]
        selected['original_validation_error']=str(technical_error or error)
        expected=expected_segment_dialogue_parts(candidate,payload.get('required_dialogue',[]),index)
        if expected is not None:
            selected['expected_segment_dialogue_parts']=expected
            expected_refs={part['turn_ref'] for part in expected}
            selected['required_dialogue']=[copy.deepcopy(turn) for turn in payload.get('required_dialogue',[])
                if turn.get('source_paragraph_id') in source_ids or turn.get('turn_ref') in expected_refs]
    item_schema=copy.deepcopy(schema['properties']['segments']['items'])
    output={'type':'object','properties':{'segment_index':{'type':'integer','enum':[index]},'segment':item_schema},
            'required':['segment_index','segment'],'additionalProperties':False}
    system=('仅修复原整集分镜中指定的一个片段。以提供的原稿、已锁定资产和前后连续状态为依据；'
        '不修改其他片段，不增加剧情，不改写、删减、重复或转移对白，不改变人物身份、已确定造型和地点。'
        '保留对白顺序与完整字符范围，片段为十秒，镜头时间连续；自然安排表演、动作、光线和既定运镜。'
        '只使用已提供的编号，不自行编造图片或声音编号。'+STORYBOARD_RULES+' '+MUSIC+' '+OVERLAYS+
        _scoped_directing_rules(original_request)+
        ' 仅返回符合指定JSON格式的segment_index和segment；segment必须是原整集segments数组中的一个片段对象。')
    if dialogue_locked:
        system+=' locked_dialogue_parts是本片段对白引用及字符范围的完整有序清单，必须逐项原样保留；source_units和前后片段仅供理解上下文，不得将其中其他对白加入本片段。对白与镜头时间可在本片段内调整。'
    else:
        system+=' previous_dialogue_parts和following_dialogue_parts是其他片段已有的对白范围，仅作为边界上下文；不得重复加入本片段。核对original_validation_error所指的原稿顺序，仅修复本片段范围内的缺漏或重复。'
        if expected is not None:system+=' expected_segment_dialogue_parts由其余片段和原对白顺序推算，是本片段应覆盖的精确对白范围；按此输出，不得重复其他片段。若自然时长无法安排，不压缩或删改原对白。'
    return {'system':system,'payload':selected,'response_format':{'type':'json_schema','json_schema':{'name':'storyboard_segment_repair','strict':True,'schema':output}},
        'patch_contract':CONTRACT,'patch_index':index,'candidate_before_patch':candidate,'original_request':copy.deepcopy(original_request)}


def _keep_unique_untimed_dialogue(replacement, turns):
    """Collapse only consecutive, fully identical source fragments in an ordered patch."""
    from itertools import groupby

    by_ref={line['turn_ref']:line for line in turns}
    flat=[]
    shots=[]
    for item in replacement:
        for shot in item['segment']['shots']:
            shots.append(shot)
            flat.extend((len(shots)-1,part) for part in shot['dialogue'])
    runs=[]
    kept=set()
    for _,group in groupby(enumerate(flat),key=lambda item:item[1][1]):
        group=list(group)
        part=group[0][1][1]
        if (len(group)>1 and part.get('delivery')!='visual_only'
                and not {'start','end'}.intersection(part)
                and len({shots[slot].get('scene_ref') for _,(slot,_) in group})==1):
            runs.append(group)
        else:
            kept.update(index for index,_ in group)
    if not runs:
        return replacement,[]
    remaining=[[] for _ in shots]
    for index,(slot,part) in enumerate(flat):
        if index in kept:
            remaining[slot].append(part)
    audit=[]
    for group in runs:
        def score(option):
            _,(slot,part)=option
            shot=shots[slot]
            seconds=shot['end']-shot['start']
            source=by_ref.get(part['turn_ref'],{}).get('source_paragraph_id')
            crowded=_speech_over_capacity(_ordered_speech_estimate(remaining[slot]+[part],by_ref)[2],seconds)
            return bool(crowded),source not in shot.get('source_paragraph_ids',()),option[0]
        index,(slot,part)=min(group,key=score)
        remaining[slot].append(part)
        kept.add(index)
        audit.append({'turn_ref':part['turn_ref'],'part_start':part['part_start'],'part_end':part['part_end'],
                      'removed_count':len(group)-1})
    result=copy.deepcopy(replacement)
    out=[shot for item in result for shot in item['segment']['shots']]
    for shot in out:
        shot['dialogue']=[]
    for index,(slot,part) in enumerate(flat):
        if index in kept:
            out[slot]['dialogue'].append(part)
    return result,audit


def _restore_timing_addressees(before, replacement, *, audit=None):
    """Time-only edits may not independently reinterpret a frozen listener."""
    by_turn = {}
    ranges = {}
    for item in before:
        for shot in item['segment']['shots']:
            for line in shot.get('dialogue', []):
                if 'addressee_ref' in line:
                    by_turn.setdefault(line['turn_ref'], set()).add(line['addressee_ref'])
                    ranges.setdefault(line['turn_ref'], []).append(line)
    locked = {k:next(iter(v)) for k,v in by_turn.items() if len(v)==1}
    for item in replacement:
        for shot in item['segment']['shots']:
            for line in shot.get('dialogue', []):
                ref = line['turn_ref']
                if 'addressee_ref' not in line:
                    continue
                recipient = locked.get(ref)
                if ref not in locked:
                    # A renamed listener begins at a specific source offset. Preserve
                    # the original assignments even when the shot cuts have moved.
                    start, end = line['part_start'], line['part_end']
                    matches = {old['addressee_ref'] for old in ranges.get(ref, ())
                               if old['part_start'] <= start and end <= old['part_end']}
                    if len(matches) != 1:
                        continue
                    recipient = matches.pop()
                if line['addressee_ref'] == recipient:
                    continue
                if audit is not None:
                    audit.append({'turn_ref':ref,'part_start':line['part_start'],'part_end':line['part_end'],
                                  'before':line['addressee_ref'],'after':recipient})
                line['addressee_ref'] = recipient


def restore_unique_omitted_tail(replacement, expected_parts, request):
    """Recover one uniquely proven suffix of an otherwise exact speech plan.

    No model-authored prose, new turn, voice reassignment or new shot. Restore
    only source bytes of the same existing turn, in its existing shot, when
    the whole segment remains feasible and lexical boundaries are valid.
    """
    actual=_canonical_dialogue_parts(replacement)
    if len(actual)!=len(expected_parts):return replacement,[]
    mismatches=[(want,got) for want,got in zip(expected_parts,actual) if want!=got]
    if len(mismatches)!=1:return replacement,[]
    want,got=mismatches[0]
    ref,a,b=want
    if got[:2]!=(ref,a) or not a<got[2]<b:return replacement,[]
    turns=request.get('payload',{}).get('required_dialogue',[])
    t=next((row for row in turns if row.get('turn_ref')==ref),None)
    if not t or not isinstance(t.get('text'),str) or b>len(t['text']) or t.get('ambiguous_visual') or t.get('ambiguous_visual_mixed'):
        return replacement,[]
    candidate=copy.deepcopy(replacement)
    hits=[line for item in candidate for shot in item['segment']['shots'] for line in shot.get('dialogue',[])
          if line.get('turn_ref')==ref and line.get('part_end')==got[2]]
    if len(hits)!=1:return replacement,[]
    line=hits[0]
    if line.get('delivery') not in ('source','off_screen') or line.get('delivery') not in (t.get('allowed_delivery') or ['source','off_screen']):
        return replacement,[]
    line['part_end']=b
    if _canonical_dialogue_parts(candidate)!=expected_parts:return replacement,[]
    view={'segments':candidate}
    from .dialogue_boundaries import issues as boundary_issues
    if boundary_issues(view,request['payload']):return replacement,[]
    changes=rebalance_dialogue_cuts(view,turns)
    if dialogue_timing_issues(view,turns,ordered_speech=True):return replacement,[]
    return candidate,[{'turn_ref':ref,'from_boundary':got[2],'through_boundary':b,
                       'restored_characters':b-got[2],'cut_adjustments':changes}]


def merge(request, raw, *, audit=None, timing_audit=None, source_tail_audit=None):
    return _merge_reply(request, raw, audit=audit, timing_audit=timing_audit, source_tail_audit=source_tail_audit)


def _retain_locked_cut_candidate(request, raw):
    """Preserve a source-locked replacement with a bad cut for a scoped retry."""
    from .storyboard_locked_pacing import enabled
    if (not enabled(request) or request.get('patch_contract') != GENERAL_CONTRACT
            or len(request.get('timing_group_scope') or []) != 1):
        return None
    try:
        return _merge_reply(request, raw, retain_bad_cut=True)
    except (ValueError, KeyError, TypeError, IndexError):
        return None


def _merge_reply(request, raw, *, audit=None, timing_audit=None, source_tail_audit=None, retain_bad_cut=False):
    from storyboard_v4_wire import _check
    from .storyboard_locked_pacing import decode_reply
    obj,_=decode_reply(raw,request)
    from .storyboard_cut_points import invalid_segment_cuts, materialize, ORDERED_SPEECH
    materialize(obj, request, strict=not retain_bad_cut)
    expand_owned(obj,request)
    shape = obj
    if retain_bad_cut:
        shape = copy.deepcopy(obj)
        op, = shape['operations']
        rows = op['replacement']
        issues = invalid_segment_cuts({'segments': rows})
        if not issues:
            raise ValueError('回执没有可定位的无效切点。')
        for issue in issues:
            segment = rows[issue['segment_index']]['segment']
            shots = segment['shots']
            cuts = segment.pop('cut_points')
            if (not 2 <= len(shots) <= 4 or len(cuts) != len(shots) - 1
                    or any(type(c) not in (int, float) or not math.isfinite(c) for c in cuts)
                    or any('start' in shot or 'end' in shot for shot in shots)):
                raise ValueError('回执镜头结构不完整。')
            # Only the schema probe gets stand-in intervals. The private candidate
            # keeps the actual invalid cuts, so publication must still reject it.
            for shot in shots:
                shot.update(start=0, end=10)
    _check(shape,request['response_format']['json_schema']['schema'])
    if request.get(ORDERED_SPEECH) or request.get('original_request',{}).get(ORDERED_SPEECH):
        turns=request.get('payload',{}).get('required_dialogue',[])
        if request.get('patch_contract')==GENERAL_CONTRACT:
            for op in obj.get('operations',[]):
                removed=deduplicate_audible_runs({'segments':op['replacement']},turns)
                if audit is not None:audit.extend(removed)
        elif request.get('patch_contract')==RANGE_CONTRACT:
            removed=deduplicate_audible_runs({'segments':obj['replacement']},turns)
            if audit is not None:audit.extend(removed)
    candidate=copy.deepcopy(request['candidate_before_patch'])
    if request['patch_contract']==CAST_PATCH:
        for key, value in obj['shot_cast'].items():
            index, shot_index = request['cast_field_scope'][key]
            shot = candidate['segments'][index]['segment']['shots'][shot_index]
            shot['visible_characters'] = [{'binding_ref': ref} for ref in value['binding_refs']]
            shot['director_plan'] = value['director_plan']
        return candidate
    if request['patch_contract']==PROP_PATCH:
        for key,refs in obj['shot_prop_refs'].items():
            index,shot_index=request['prop_field_scope'][key]
            candidate['segments'][index]['segment']['shots'][shot_index]['prop_refs']=refs
        return candidate
    if request['patch_contract']==SILENT_TAIL_CONTRACT:
        index=request['silent_tail_index'];rows=candidate['segments']
        if silent_tail_index(candidate)!=index:raise ValueError('原零时长镜头已变化。')
        addition=obj['append_segment'];shots=addition.get('segment',{}).get('shots',[])
        if not shots or any(shot.get('dialogue')!=[] for shot in shots):raise ValueError('新增延续镜头必须无对白。')
        if timing_error_indices({'segments':[addition]}):raise ValueError('新增延续镜头时间不完整。')
        rows[index]['segment']['shots'].pop()
        rows.insert(index+1,addition)
    elif request['patch_contract']==RANGE_CONTRACT:
        start=request['range_start_index'];end=request['range_end_index'];rows=candidate['segments'];replacement=obj['replacement']
        if not 0<=start<end<=len(rows) or not replacement:raise ValueError('分镜返修范围无效。')
        if replacement==rows[start:end]:raise ValueError('分镜返修没有修改。')
        expected=[{'segment':{'shots':[{'dialogue':request['range_expected_parts']}]}}]
        expected_parts=_canonical_dialogue_parts(expected)
        if request.get(ORDERED_SPEECH) or request.get('original_request',{}).get(ORDERED_SPEECH):
            replacement,restored=restore_unique_omitted_tail(replacement,expected_parts,request)
            if source_tail_audit is not None:source_tail_audit.extend(restored)
        if _canonical_dialogue_parts(replacement)!=expected_parts:
            if request.get(ORDERED_SPEECH) or request.get('original_request',{}).get(ORDERED_SPEECH):
                replacement,repeats=_keep_unique_untimed_dialogue(replacement,request['payload'].get('required_dialogue',[]))
            else:
                repeats=[]
            if not repeats or _canonical_dialogue_parts(replacement)!=expected_parts:
                raise ValueError('范围返修的对白不完整、重复或顺序错误。')
            if audit is not None:audit.extend(repeats)
        budget=(request.get('payload') or {}).get('range_pacing_budget') or {}
        if len(replacement)<budget.get('minimum_replacement_segments',1):
            raise ValueError('对白合计超过现有十秒段容量，不能只挪镜头切点。')
        if request.get('lock_timing_delivery'):
            _restore_timing_addressees(rows[start:end], replacement, audit=timing_audit)
            if _canonical_dialogue_parts(rows[start:end], lock_delivery=True) != _canonical_dialogue_parts(replacement, lock_delivery=True):
                raise ValueError('时间修复不得变更对白呈现方式或声音归属。')
        existing=_range_action_sources(rows,start,end,request['original_request']['payload'])
        lost=existing-_action_sources(replacement,request['original_request']['payload'])
        if lost:
            raise ValueError('范围返修遗漏原有动作出处：'+','.join(sorted(lost)))
        rows[start:end]=replacement
    elif request['patch_contract']==GENERAL_CONTRACT:
        segments=candidate['segments'];ops=obj['operations'];spans=[]
        groups=request.get('timing_group_scope')
        if groups and sorted((op['start_index'],op['start_index']+op['delete_count']) for op in ops)!=[
                tuple(row) for row in groups]:
            raise ValueError('对白时长返修必须逐组匹配本次确认范围，不得挪用别组片段。')
        issued={g['start_index']:g for g in request['payload'].get('timing_repair_groups',[])}
        budgets={index:g.get('minimum_replacement_segments',1) for index,g in issued.items()}
        root_before={k:v for k,v in candidate.items() if k!='segments'}
        if request.get('timing_patch_indices') and request.get('timing_patch_policy')=='contiguous_range_v2':
            if {k:v for k,v in obj['root_fields'].items() if k!='appearance_candidates'}!={k:v for k,v in root_before.items() if k!='appearance_candidates'}:
                raise ValueError('时间修复不得修改集数或其他根字段。')
            # An older wire schema requested these descriptions in timing-only
            # replies. Use the frozen originals before checking operation scope.
            obj['root_fields']=root_before
        for op in ops:
            group=issued.get(op['start_index'],{})
            needed=budgets.get(op['start_index'],1)
            if groups and len(op['replacement'])<needed:
                if group.get('reference_capacity_split_indices'):
                    raise ValueError(f'第{op["start_index"]+1}段所属组仍有必需参考图超限，至少需{needed}个十秒段。')
                raise ValueError(f'第{op["start_index"]+1}段所属组的全部对白至少需{needed}个十秒段，不能只挪切点。')
            if group.get('capacity_only'):
                index=op['start_index']
                _check_capacity_split(segments[index:index+1],op['replacement'],request['original_request'])
        affected=request.get('affected_patch_indices')
        if affected:
            if obj['root_fields']!={k:v for k,v in candidate.items() if k!='segments'}:
                raise ValueError('场次补齐后的返修不能修改分镜片段以外的字段。')
            for op in ops:
                start,end=op['start_index'],op['start_index']+op['delete_count']
                if start>=end or not op['replacement'] or any(index not in affected for index in range(start,end)):
                    raise ValueError('场次补齐后的返修只能替换已定位的问题片段。')
        if request.get('reference_only_prop_patch'):
            from .scene_look_integrity import issues as binding_issues
            for op in ops:
                index=op['start_index']
                if op['delete_count']!=1 or len(op['replacement'])!=1 or index>=len(segments):
                    raise ValueError('道具图返修只能逐段保留镜头并替换道具图引用。')
                def protected(item):
                    result=copy.deepcopy(item)
                    segment=result.get('segment', result)
                    for shot in segment.get('shots', []):
                        shot.pop('prop_refs', None)
                    return result
                if protected(segments[index]) != protected(op['replacement'][0]):
                    raise ValueError('道具图返修不得改写原有对白、动作、站位或镜头。')
                original=request['original_request']
                if any('prop_ref' in row for row in binding_issues({'segments':op['replacement']},original)):
                    raise ValueError('道具图返修仍有不属于当前场次的引用。')
        timing_indices=request.get('timing_patch_indices')
        if request.get('timing_patch_policy')=='contiguous_range_v2':
            ops=[op for op in ops if not (op['delete_count']==1 and len(op['replacement'])==1
                and op['start_index']<len(segments) and op['replacement'][0]==segments[op['start_index']])]
        if timing_indices:
            def dialogue_parts(item):
                return [(line.get('turn_ref'),line.get('part_start'),line.get('part_end')) for shot in item['segment']['shots'] for line in shot.get('dialogue',[])]
            if obj['root_fields']!=root_before:raise ValueError('时间修复不得修改非片段字段。')
            for op in ops:
                index=op['start_index']
                if request.get('timing_patch_policy')=='contiguous_range_v2':
                    end=index+op['delete_count']
                    if op['delete_count']==1 and len(op['replacement'])==1 and index<len(segments) and op['replacement'][0]==segments[index]:
                        continue
                    if (op['delete_count']<1 or not op['replacement'] or end>len(segments)
                            or any(i not in timing_indices for i in range(index,end))):
                        raise ValueError('时间修复只能替换受影响的连续片段。')
                    if request.get('dialogue_groups_repair'):
                        locked=issued[index]['locked_dialogue_parts']
                        expected_parts=_canonical_dialogue_parts([{'segment':{'shots':[{'dialogue':locked}]}}])
                        before_ids={pid for row in segments[index:end] for shot in row['segment']['shots']
                                    for pid in shot.get('source_paragraph_ids',[])}
                        after_ids={pid for row in op['replacement'] for shot in row['segment']['shots']
                                   for pid in shot.get('source_paragraph_ids',[])}
                        source_actions={unit['paragraph_id'] for unit in request['original_request']['payload']['source_units']
                                        if unit.get('kind')=='action'}
                        if not before_ids & source_actions <= after_ids:
                            raise ValueError('对白修复不得删除问题片段原有的动作出处。')
                    else:
                        expected_parts = _canonical_dialogue_parts(segments[index:end])
                    if request.get(ORDERED_SPEECH) or request.get('original_request',{}).get(ORDERED_SPEECH):
                        op['replacement'],restored=restore_unique_omitted_tail(op['replacement'],expected_parts,request)
                        if source_tail_audit is not None:source_tail_audit.extend(restored)
                    actual_parts = _canonical_dialogue_parts(op['replacement'])
                    if expected_parts != actual_parts:
                        mismatch = next(i for i in range(max(len(expected_parts),len(actual_parts)))
                            if expected_parts[i:i+1] != actual_parts[i:i+1])
                        expected = expected_parts[mismatch] if mismatch < len(expected_parts) else '无额外对白'
                        actual = actual_parts[mismatch] if mismatch < len(actual_parts) else '未交付'
                        raise ValueError(f'时间修复不得遗漏、重复或改写对白范围。'
                                         f'第{index+1}至{end}段，第{mismatch+1}项预期{expected}，实际{actual}。')
                    if request.get('lock_timing_delivery'):
                        _restore_timing_addressees(segments[index:end], op['replacement'], audit=timing_audit)
                        if _canonical_dialogue_parts(segments[index:end], lock_delivery=True) != _canonical_dialogue_parts(op['replacement'], lock_delivery=True):
                            raise ValueError('时间修复不得变更对白呈现方式或声音归属。')
                else:
                    if index not in timing_indices or op['delete_count']!=1 or len(op['replacement'])!=1:raise ValueError('时间修复只能替换指定的一个片段。')
                    if dialogue_parts(op['replacement'][0])!=dialogue_parts(segments[index]):raise ValueError('时间修复不得修改、增加或转移对白引用。')
        if not ops and obj['root_fields']=={k:v for k,v in candidate.items() if k!='segments'}:raise ValueError('分镜返修没有修改。')
        for op in ops:
            start=op['start_index'];end=start+op['delete_count']
            if end>len(segments) or (not op['delete_count'] and not op['replacement']):raise ValueError('分镜返修操作范围无效。')
            if any(start<other_end and other_start<end or start==other_start for other_start,other_end in spans):raise ValueError('分镜返修操作重叠。')
            spans.append((start,end))
        for op in sorted(ops,key=lambda x:x['start_index'],reverse=True):
            segments[op['start_index']:op['start_index']+op['delete_count']]=op['replacement']
        candidate={**obj['root_fields'],'segments':segments}
    else:
        locked=request.get('payload',{}).get('locked_dialogue_parts')
        if locked is not None:
            parts=[{'turn_ref':line.get('turn_ref'),'part_start':line.get('part_start'),'part_end':line.get('part_end')}
                   for shot in obj['segment'].get('segment',{}).get('shots',[]) for line in shot.get('dialogue',[])]
            if parts!=locked:raise ValueError('本次返修不得修改、增加或转移已有对白引用。')
        candidate['segments'][request['patch_index']]=obj['segment']
    return candidate
