"""Provider wire for bounded timing repairs: local speech and root ownership."""
import copy
import json
import math

KEY='storyboard_locked_pacing_wire'
LEGACY_CONTRACT='R52_LOCKED_REPAIR_SPEECH_CURSOR_V1'
COUNT_CONTRACT='R52_LOCKED_REPAIR_SPEECH_TAKE_V2'
REMAINDER_KEY='storyboard_locked_speech_remainder'
CROSS_SEGMENT_COUNTS='storyboard_lock_multi_segment_speech_counts'
CONTRACT='R52_LOCKED_REPAIR_SPEECH_END_REF_V3'
END_REF='speech_end_ref'
SILENT='SILENT'
RULE=(
    '时间返修仅返回 operations，每个已发放组只填 replacement。纯时长问题只调整该组切点和对白分配，'
    '保留已锁定剧情动作、人物造型、道具和场景。同一镜头需要延续时补同场反应或动作结果，不重演原动作。'
    '逐项保留组内 retained_action_paragraph_ids 对应的原动作及其镜头出处。'
    '某组另有明确列出的引用或动作缺项时，只按该组 issues 补正对应项，其他视觉内容不改。'
    '不要返回 root_fields、appearance_candidates、造型描述、对白文字、说话人、受话人、音色、发声方式或旧 dialogue 数组。'
    '每镜只填 speech_take：本镜实际分配几项就填几，未分配填0。visual_only占一项，只在原物件显示、不发声。填写的是本镜数量，不是对白编号或累计数量。'
                '程序从组内第一项起，按镜头顺序向后取本镜数量；跨十秒段不归零、不重复消费，自动恢复原文、说话人和音色。'
    '同句跨镜连读，切到听者反应时原声继续；只有原稿明确停顿或打断才可中断。'
    '全组数量相加必须等于 total_speech_parts。'
    '先为每镜安排自然语速和必要停顿，同一句跨镜连续发声可合计时间，另计不能并行的动作。8.5秒仅作规划参考，可用满10秒，不固定留白；'
    '激动、急切时允许适度加快，估算已考虑情绪；不靠吞字、抢话或静音挤时间。能调原段切点先调，确实放不下才在该组增加完整十秒段；'
    'locked_speech里标记continues_previous_turn的项目，从上一项原话的下一字接续，听者保持闭口，声音不换人。'
    '同一句未结束时安排紧邻的下一镜或下一段，不能在中间插入一整个无对白十秒段。'
    '对白移走后同步改对应description和director_plan，保留动作和反应，撤掉原镜的继续发声指令。'
)

def rule(request):
    system = _allocation_rule(request)
    feedback=request.get('speech_count_feedback') or {}
    actual,expected=feedback.get('previous_total'),feedback.get('required_total')
    if (request.get(KEY)==COUNT_CONTRACT and request.get('locked_range_group')
            and type(actual) is int and type(expected) is int and actual!=expected):
        system+=('\n上一轮 speech_take 合计为'+str(actual)+'，本范围实际只发行了'+str(expected)+
                 '项。仅领取尚未分配的项，已分完的后续镜填0。')
    return system


def _allocation_rule(request):
    if request.get(KEY)==COUNT_CONTRACT:
        if request.get(CROSS_SEGMENT_COUNTS):
            return RULE.replace('全组数量相加必须等于 total_speech_parts。',
                'total_speech_parts 是整个 replacement 的总数。所有十秒段共用这张清单，进入下一段不会重新从第一项开始。'
                '逐镜填写该镜实际领取数量，最后核对每镜相加等于 total_speech_parts。'
                '每段建议分配只用于规划，不能重复领取已有对白。')
        if request.get(REMAINDER_KEY):
            return RULE.replace('全组数量相加必须等于 total_speech_parts。',
                '仅 schema 允许 -1 的组可以使用它，且整个 replacement 最多一次。'
                '它把该组剩余清单全部分配到本镜，此后的所有片段也只能填0。'
                '多段共用一张清单，逐镜填写实际数量。全组数量相加必须等于 total_speech_parts。')
        return RULE
    start=RULE.index('每镜只填 speech_take')
    end=RULE.index('先为每镜',start)
    if request.get(KEY)==CONTRACT:
        return (RULE[:start]+'每镜只填 speech_end_ref，选择本镜最后呈现的锁定项编号。本镜不呈现清单内容时填 SILENT。'
                '从本组尚未呈现的第一项接到该编号，听觉对白按原话说完，visual_only只按原物件显示，不发声。'
                '同一编号不能再次用作结束。呈现清单内容的最后一镜选本组清单末项。例：首镜说到 S03，下一镜因原稿明确打断而静默，'
                '后镜接着说到 S05，依次填 S03、SILENT、S05。无需填写对白数量。'+RULE[end:])
    return (RULE[:start]+'仅填写 speech_through：本组累计对白结束序号；跨片段不归零，'
            '无对白沿用上一镜的值，最后一镜达到 total_speech_parts。'+RULE[end:])


def enabled(request):
    return request.get(KEY) in (CONTRACT,COUNT_CONTRACT,LEGACY_CONTRACT)


def decode_reply(raw, request):
    """A repeated end reference emits no words, just like SILENT. Compare
    differing envelopes only after decoding every one against the same ledger.
    Return the original wire object so the normal whole-episode checks still run.
    """
    from .response_json import CONFLICTING_ROOTS, decode_response, iter_response_objects
    try:
        return decode_response(raw)
    except ValueError as exc:
        if str(exc)!=CONFLICTING_ROOTS or request.get(KEY)!=CONTRACT:
            raise
    first=None
    canonical=None
    count=0
    for root in iter_response_objects(raw):
        if first is None:
            first=copy.deepcopy(root)
        expand(root,request)
        compiled=json.dumps(root,ensure_ascii=False,sort_keys=True,separators=(',',':'))
        if count and compiled!=canonical:
            raise ValueError(CONFLICTING_ROOTS)
        canonical=compiled
        count+=1
    return first,count


def _end_labels(source):
    return [f'S{index:02d}' for index in range(1,len(source)+1)]

def install(request):
    payload=request.get('payload',{})
    issues=[i for g in payload.get('timing_repair_groups',[]) for i in g.get('issues',[])]
    if request.get('storyboard_ordered_speech') and request.get('storyboard_group_speech_scope')=='R52_STORYBOARD_GROUP_SPEECH_SCOPE_V1':
        if (request.get('timing_group_scope')
                and (request.get('dialogue_groups_repair') or (request.get('lock_timing_delivery')
                     and any(i.get('code') in ('COMPRESSED_DIALOGUE','INVALID_SEGMENT_CUTS','MISSING_ACTION_ANCHOR') for i in issues)))
                and not any(i.get('code')=='MISSING_VOICE_EVIDENCE' for i in issues)):
            request[KEY]=COUNT_CONTRACT
        elif request.get('patch_contract')=='R52_STORYBOARD_RANGE_REPAIR_V1':
            # A bounded scope already has a proven source interval. Do not
            # invent a presentation decision for a genuinely ambiguous turn.
            group=_range_group(request)
            if group is not None:
                request['locked_range_group']=group
                request[KEY]=COUNT_CONTRACT
    if request.get(KEY)==COUNT_CONTRACT:
        request[REMAINDER_KEY]=True
        request[CROSS_SEGMENT_COUNTS]=True
    return request

def _range_group(request):
    required=request.get('range_expected_parts')
    rows=(request.get('candidate_before_patch') or {}).get('segments') or []
    start,end=request.get('range_start_index'),request.get('range_end_index')
    if (type(start) is not int or type(end) is not int or not 0<=start<end<=len(rows)
            or not isinstance(required,list)):
        return None
    parts=range_locked_parts((request.get('original_request') or request)['payload'],rows,start,end,required)
    if parts is None:
        return None
    return {'start_index':start,'replace_count':end-start,'segments':rows[start:end],
            'locked_dialogue_parts':parts,'issues':request['payload'].get('technical_issues',[])}


def range_locked_parts(payload, rows, start, end, required):
    from .source_content import bind_listeners, prepare_listeners
    # A retained request can predate source listener annotation. Project it on
    # private turn records so both captured parts and missing tails use it.
    payload = {**payload, 'required_dialogue': [dict(t) for t in payload.get('required_dialogue', ())]}
    prepare_listeners(payload)
    turns = {t['turn_ref']: t for t in payload['required_dialogue']}
    basis={'segments':copy.deepcopy(rows)}
    repaired=bind_listeners(basis,payload)
    recovered={row['turn_ref'] for row in repaired}
    captured=list(_shots(basis['segments'][start:end]))
    old=[line for shot in captured for line in shot.get('dialogue',[])]
    first_by_turn={line['turn_ref']:line for line in old
                   if line.get('part_start')==0 and line.get('turn_ref') in recovered}
    for line in old:
        ref=line.get('turn_ref')
        first=first_by_turn.get(ref)
        source=(turns.get(ref) or {}).get('source_paragraph_id')
        if (first and source and first.get('voice_evidence_ref')==source
                and all(line.get(k)==first.get(k) for k in
                        ('voice_stage','voice_gender','speaker_choice','addressee_ref','delivery'))):
            line['voice_evidence_ref']=source
    def metadata(line):
        return {k:line.get(k) for k in ('delivery','speaker_choice','voice_stage','voice_gender','voice_evidence_ref','addressee_ref')}
    result=[]
    for part in required:
        ref,a,b=part['turn_ref'],part['part_start'],part['part_end']
        turn=turns.get(ref)
        if (not turn or not turn.get('speaker_ref') or turn.get('ambiguous_os') or turn.get('ambiguous_visual')
                or any(x!=turn.get('speaker_ref') for x in (turn.get('allowed_speaker_choices') or ()))):
            return None
        allowed=turn.get('allowed_delivery') or ['source']
        if 'source' not in allowed and len(allowed)!=1:return None
        exact=[line for line in old if line.get('turn_ref')==ref and type(line.get('part_start')) is int
               and type(line.get('part_end')) is int and a<=line['part_start']<line['part_end']<=b
               and (not line.get('speaker_choice') or line['speaker_choice']==turn['speaker_ref'])
               and (line.get('delivery') or 'source') in allowed]
        # Prefer the already valid complete original assignment over a
        # shorter repeated prefix; preserve its exact presentation metadata.
        covering=[x for x in exact if x['part_start']==a and x['part_end']==b]
        if covering:
            if len({tuple(metadata(x).items()) for x in covering})!=1:return None
            result.append({**part,**metadata(covering[0])})
            continue
        pos=a;chain=[]
        while pos<b:
            next_rows=[x for x in exact if x['part_start']==pos]
            if not next_rows:break
            right=max(x['part_end'] for x in next_rows)
            options=[x for x in next_rows if x['part_end']==right]
            if len({tuple(metadata(x).items()) for x in options})!=1:return None
            chain.append({**part,**metadata(options[0]),'part_start':pos,'part_end':right})
            pos=right
        if pos==b:
            result.extend(chain);continue
        # Unambiguous missing source may have no historical visual delivery.
        # Keep the confirmed prefix and use the original source voice for the
        # rest. Unknown voice traits are not fabricated; identity stays exact.
        stable=[metadata(x) for x in chain]
        if stable and any(x!=stable[0] for x in stable):return None
        listener=turn.get('source_listener') or {}
        defaults={'delivery':'source' if 'source' in allowed else allowed[0],
                  'speaker_choice':None,'voice_stage':'unknown','voice_gender':'unknown',
                  'voice_evidence_ref':'','addressee_ref':listener.get('person_ref') if isinstance(listener,dict) else None}
        if stable:defaults=stable[0]
        result.extend(chain)
        result.append({**part,**defaults,'part_start':pos})
    # Presentation may change across a cut; the recipient of one source
    # turn must agree across the selected parts and any retained neighbours.
    recipients = {}
    selected = {item['turn_ref'] for item in result}
    retained = [line for shot in _shots(basis['segments'][:start] + basis['segments'][end:])
                for line in shot.get('dialogue', ()) if line.get('turn_ref') in selected]
    from .source_content import advance_listener
    for line in sorted([*result, *retained], key=lambda x:(x['turn_ref'], x['part_start'])):
        if not advance_listener(recipients, turns[line['turn_ref']], line, payload.get('person_roster', ()), payload):
            return None
    return result

def _turns(request):
    return {t['turn_ref']:t for t in (request['payload'].get('required_dialogue') or [])}

def chunks(group, turns):
    """Freeze one gapless ledger. Only pause or issued safe boundaries can split."""
    from .storyboard_wire_ownership import boundaries
    from .storyboard_speech_choices import _seconds
    out=[]
    for part in group.get('locked_dialogue_parts',[]):
        ref,a,b=part['turn_ref'],part['part_start'],part['part_end']
        t=turns[ref]
        if type(a) is not int or type(b) is not int or not 0<=a<b<=len(t['text']):
            raise ValueError('返修锁定对白原文范围无效。')
        safe=boundaries(t)
        pauses=set(t.get('pause_candidate_offsets') or ())&set(safe)
        preferred=sorted(x for x in pauses if a<x<b)
        # Long phrases may be placed together again in one shot. Prefer
        # already-issued natural pauses; fall back only to lexical-safe points.
        edges=[a]
        if part.get('delivery')!='visual_only' and _seconds(ref,a,b,t)>4:
            edges.extend(preferred)
        edges.append(b)
        points=[a]
        for left,right in zip(edges,edges[1:]):
            while part.get('delivery')!='visual_only' and _seconds(ref,left,right,t)>7.7:
                fits=[x for x in safe if left<x<right and 3<=_seconds(ref,left,x,t)<=6.0]
                if not fits:break
                left=max(fits);points.append(left)
            points.append(right)
        for start,end in zip(points,points[1:]):
            line={k:v for k,v in part.items() if v is not None or k=='addressee_ref'}
            out.append({**line,'part_start':start,'part_end':end})
    return out

def native_lines(parts):
    """Join adjacent chunks of the same turn/presentation within one shot."""
    out=[]
    for p in parts:
        row=dict(p)
        if out and out[-1]['part_end']==row['part_start'] and (
                {k:v for k,v in out[-1].items() if k not in ('part_start','part_end')}==
                {k:v for k,v in row.items() if k not in ('part_start','part_end')}):
            out[-1]['part_end']=row['part_end']
        else:
            out.append(row)
    return out

def _shots(segments):
    for row in segments:
        segment=row.get('segment') or {}
        if 'first_shot' in segment:
            yield segment['first_shot']
            yield from segment.get('following_shots',[])
        else:
            yield from segment.get('shots',[])

def _range_key(group):
    return (group['start_index'],group['replace_count'])

def _group_key(group):
    a,b=_range_key(group)
    return f'GROUP_{a+1}_{b}'

def _scope_bindings(group):
    if not group.get('issues') or any(i.get('code') not in ('COMPRESSED_DIALOGUE','INVALID_SEGMENT_CUTS') for i in group['issues']):
        return None
    return {r['binding_ref'] for s in _shots(group['segments']) for r in s.get('visible_characters',[])}

def _repair_windows(source, turns, scenes):
    """Plan at scene boundaries and return one gapless allocation of the locked items."""
    from .storyboard_speech_choices import SEGMENT_SECONDS, window_budget, natural_budget
    windows=[]
    start=0
    previous=None
    seconds=reading=0.0
    for index,line in enumerate(source):
        scene=scenes.get(turns[line['turn_ref']].get('source_paragraph_id'))
        combined,pace=natural_budget(native_lines(source[start:index+1]),turns)
        if index>start and (scene!=previous or (seconds>0 and pace>SEGMENT_SECONDS)):
            windows.append({'first_part':start+1,'last_part':index,'parts':index-start,**window_budget(seconds,reading)})
            start=index
            combined,pace=natural_budget([line],turns)
        seconds,reading=combined,pace
        previous=scene
    if source:
        windows.append({'first_part':start+1,'last_part':len(source),'parts':len(source)-start,**window_budget(seconds,reading)})
    return windows

def outgoing(request,response_format,payload):
    """Replace writable dialogue with a cursor and omit the frozen root."""
    from .storyboard_wire_ownership import _walk
    from .storyboard_speech_choices import _seconds, scene_by_paragraph
    from .storyboard_scene_scope import state_people,restrict_state_schema
    from .storyboard_repair import _range_action_sources
    turns=_turns(request)
    scenes=scene_by_paragraph(request['original_request']['payload'])
    root=response_format['json_schema']['schema']; props=root['properties']
    range_group=request.get('locked_range_group')
    if range_group is not None:
        # Range does not own editable root fields in either wire version.
        envelope=[(range_group,props,{'segments':payload.pop('affected_segments',[])})]
        payload['locked_range']=envelope[0][2]
    else:
        props.pop('root_fields',None); root['required'].remove('root_fields')
        groups=request['payload']['timing_repair_groups']
        outgoing_groups={_range_key(g):g for g in payload['timing_repair_groups']}
        envelope=[(g,props['operations']['properties'][_group_key(g)],outgoing_groups[_range_key(g)]) for g in groups]
    for group,variant,dst in envelope:
        source=chunks(group,turns);total=len(source);allowed=_scope_bindings(group)
        group_people=state_people(payload,allowed) if allowed is not None and payload.get('shot_reference_scopes') else None
        original_payload=request['original_request']['payload']
        rows=request['candidate_before_patch']['segments']
        first,count=_range_key(group)
        dst['retained_action_paragraph_ids']=sorted(_range_action_sources(rows,first,first+count,original_payload))
        anchors=request.get(KEY)==CONTRACT
        labels=_end_labels(source) if anchors else []
        def visit(node):
            fields=node.get('properties') or {}
            if 'dialogue' in fields and 'director_plan' in fields:
                fields.pop('dialogue');node['required'].remove('dialogue')
                legacy=request.get(KEY)==LEGACY_CONTRACT
                if anchors:
                    field=END_REF
                    fields[field]={'type':'string','enum':[SILENT,*labels],
                                   'description':'Last issued speech reference spoken in this shot, or SILENT.'}
                else:
                    field='speech_through' if legacy else 'speech_take'
                    accepts_remainder=request.get(REMAINDER_KEY) and not request.get(CROSS_SEGMENT_COUNTS) and total>0
                    fields[field]={'type':'integer','enum':([-1] if accepts_remainder else [])+list(range(total+1)),
                        'description':('Cumulative locked speech parts through this shot.' if legacy else
                                       'Number of locked parts in this shot. Silent shot: 0.'
                                       + (' Last content shot may use -1 to take the remaining parts.' if accepts_remainder else ''))}
                node['required'].append(field)
            if group_people is not None and 'person_states' in fields:
                restrict_state_schema(fields,group_people)
            if allowed is not None and 'visible_characters' in fields:
                arr=fields['visible_characters']
                binding=(arr.get('items') or {}).get('properties',{}).get('binding_ref',{})
                published=binding.get('enum')
                if published is not None:
                    kept=[r for r in published if r in allowed]
                    if kept:binding['enum']=kept
                    else:binding.pop('enum',None);arr['maxItems']=0;arr['minItems']=0
        _walk(variant,visit)
        dst['locked_speech']=[{'number':i,'speaker_ref':line.get('speaker_choice') or turns[line['turn_ref']].get('speaker_ref'),
                              'source_paragraph_id':turns[line['turn_ref']].get('source_paragraph_id'),
                              'delivery':line.get('delivery') or 'source',
                              'source_voice_mode':turns[line['turn_ref']].get('voice_mode'),
                              'exact_words':turns[line['turn_ref']]['text'][line['part_start']:line['part_end']],
                              'spoken_seconds_floor':0 if line.get('delivery')=='visual_only' else
                                 math.ceil(_seconds(line['turn_ref'],line['part_start'],line['part_end'],turns[line['turn_ref']])*100)/100}
                             for i,line in enumerate(source,1)]
        for entry, previous, current in zip(dst['locked_speech'][1:], source, source[1:]):
            if (previous['turn_ref'] == current['turn_ref'] and previous['part_end'] == current['part_start']
                    and previous.get('delivery') != 'visual_only' and current.get('delivery') != 'visual_only'):
                entry['continues_previous_turn'] = True
        if anchors:
            for label,entry in zip(labels,dst['locked_speech']):
                entry.pop('number')
                entry['end_ref']=label
            overflows=payload.get('segments_needing_more_than_ten_seconds',[])
            first=group['start_index']
            if (any(first<=row['segment_index']<first+group['replace_count'] for row in overflows)
                    or (request.get('locked_range_group') is not None
                        and (payload.get('range_pacing_budget') or {}).get('spoken_seconds_floor',0)>10)):
                windows=_repair_windows(source,turns,scenes)
                if len(windows)>1:
                    dst['suggested_segment_end_refs']=[labels[w['last_part']-1] for w in windows]
        else:
            dst['total_speech_parts']=total
            if request.get(KEY)==COUNT_CONTRACT:
                windows=_repair_windows(source,turns,scenes)
                if windows:
                    dst['speech_pacing_windows']=windows
        if allowed is not None:dst['frozen_visible_binding_refs']=sorted(allowed)
        for field in ('locked_dialogue_parts','speech_choices','recommended_speech_sequence'):
            dst.pop(field,None)
        for shot in _shots(dst['segments']):
            shot.pop('dialogue',None)
    for key in ('required_dialogue','dialogue_continuation_order','locked_root_fields','expected_range_dialogue_parts'):
        payload.pop(key,None)
    # Source dialogue is already included once in the exact ledger.
    for row in payload.get('source_units',[]):
        if row.get('kind') in ('dialogue','dialogue_continuation'):
            row.pop('text',None)
    return response_format,payload

def explain_count_failure(source,request):
    """Give a bounded retry the actual cursor error once, never loop on it."""
    prior=source.get('request') or {}
    group=request.get('locked_range_group')
    if (not group or request.get(KEY)!=COUNT_CONTRACT or prior.get(KEY)!=COUNT_CONTRACT
            or not request.get(CROSS_SEGMENT_COUNTS) or not prior.get(CROSS_SEGMENT_COUNTS)
            or not prior.get('locked_range_group') or prior.get('speech_count_feedback')
            or source.get('status')!='FAILED' or source.get('stage')!='response_format'
            or prior.get('range_expected_parts')!=request.get('range_expected_parts')):return
    ledger=chunks(group,_turns(request))
    if not ledger or chunks(prior['locked_range_group'],_turns(prior))!=ledger:return
    try:
        obj,_=decode_reply(source.get('raw',''),prior)
        if not isinstance(obj,dict) or set(obj)!={'replacement'}:return
        counts=[s['speech_take'] for s in _shots(obj['replacement'])]
    except (TypeError,KeyError,ValueError,AttributeError):return
    if not counts or any(type(n) is not int or n<0 for n in counts) or sum(counts)==len(ledger):return
    request['speech_count_feedback']={'previous_total':sum(counts),'required_total':len(ledger)}
    request['payload']['speech_count_feedback']=dict(request['speech_count_feedback'])



def _restore_undercount(shots,ledger,turns):
    """Correct a short count only from the issued, ordered speech ledger.
    Keep on-camera speech in its one identified shot. Only off-screen or
    internal turns may span adjacent shots carrying that exact source ID.
    All speaker, listener and delivery fields are immutable.
    """
    from .storyboard_repair import _ordered_speech_estimate
    counts=[s.get('speech_take') for s in shots]
    if (not counts or any(type(n) is not int or n<0 for n in counts)
            or not 0<sum(counts)<len(ledger) or len(ledger)>256):return
    cues=[]
    for s in shots:
        refs=(s.get('shot_references') or s).get('source_paragraph_ids')
        if (type(s.get('start')) not in (int,float) or type(s.get('end')) not in (int,float)
                or not isinstance(refs,list) or not all(isinstance(x,str) for x in refs)):return
        cues.append(set(refs))
    slots={};sources={}
    for part in ledger:
        ref=part['turn_ref'];t=turns[ref];pid=t.get('source_paragraph_id')
        if (not pid or sources.setdefault(pid,ref)!=ref or part.get('delivery')=='visual_only'
                or not t.get('speaker_ref') or t.get('ambiguous_visual') or t.get('speaker_choices')):return
        if ref in slots:continue
        indices=[i for i,pins in enumerate(cues) if pid in pins]
        if not indices or len(indices)!=indices[-1]-indices[0]+1:return
        if t.get('voice_mode') not in ('internal','off_screen','voice_over'):
            if len(indices)!=1 or not counts[indices[0]]:return
        slots[ref]=indices
    # All possible splits are between already issued chunks. Prefer the
    # proposed quantities and leave headroom in the quieter shots.
    paths={0:(0,0.0,())}
    for n,(shot,take) in enumerate(zip(shots,counts)):
        duration=shot['end']-shot['start']
        if not 0<duration<=10:return
        nxt={}
        for start,(edits,pressure,order) in paths.items():
            for stop in range(start,len(ledger)+1):
                if stop>start and n not in slots[ledger[stop-1]['turn_ref']]:break
                if stop==start and any(n in slots[r] for r in slots) and take:continue
                seconds=_ordered_speech_estimate(native_lines(ledger[start:stop]),turns)[2] if stop>start else 0
                if seconds>duration+1e-6:break
                score=(edits+abs(take-(stop-start)),pressure+(seconds/duration)**2,order+(stop-start,))
                if stop not in nxt or score<nxt[stop]:nxt[stop]=score
        paths=nxt
        if not paths:return
    if len(ledger) in paths:
        for shot,count in zip(shots,paths[len(ledger)][2]):shot['speech_take']=count


def _decode_group(replacement,group,turns,*,legacy,anchors=False,allow_remainder=False):
    if not isinstance(replacement,list):raise ValueError('组内只允许 replacement 数组。')
    replacement=copy.deepcopy(replacement);shots=list(_shots(replacement))
    ledger=chunks(group,turns);pos=0;allowed=_scope_bindings(group)
    points={label:index for index,label in enumerate(_end_labels(ledger),1)} if anchors else {}
    field=END_REF if anchors else 'speech_through' if legacy else 'speech_take'
    stale={END_REF,'speech_take','speech_through','dialogue'}-{field}
    if field=='speech_take' and not allow_remainder and len(replacement)>1:
        _restore_undercount(shots,ledger,turns)
    for shot in shots:
        marker=shot.pop(field,None)
        if anchors:
            stop=pos if marker==SILENT else points.get(marker,-1) if isinstance(marker,str) else -1
            # Repeating the current endpoint advances no speech. This makes
            # an unchanged cursor equivalent to an explicit silent shot.
            if stop<pos or stale.intersection(shot):
                raise ValueError('对白结束编号无效、倒退，或同时返回了旧对白字段。')
        else:
            if type(marker) is int and marker == -1 and allow_remainder and pos < len(ledger):
                stop=len(ledger)
            else:
                stop=(marker if legacy else pos+marker) if type(marker) is int and marker>=0 else -1
            if not pos<=stop<=len(ledger) or stale.intersection(shot):
                raise ValueError('对白数量或结束序号越界、倒退，或同时返回了旧对白字段。')
        refs=(shot.get('shot_references') or {}).get('visible_characters',shot.get('visible_characters',[]))
        if allowed is not None and any(row.get('binding_ref') not in allowed for row in refs):
            raise ValueError('纯时间返修不得变更原问题段的人物造型。')
        shot['dialogue']=native_lines(ledger[pos:stop]);pos=stop
    if not shots or pos!=len(ledger):
        raise ValueError(f'全组镜头必须完整分配 {len(ledger)} 项锁定对白。')
    return replacement

def expand(value,request,*,strict=True):
    """Materialize the exact locked ledger once before native validation."""
    if not enabled(request) or not isinstance(value,dict):
        return False
    range_group=request.get('locked_range_group')
    if range_group is not None:
        try:
            if set(value)!={'replacement'}:raise ValueError('范围返修只允许 replacement，不得返回造型或其他根字段。')
            value['replacement']=_decode_group(value['replacement'],range_group,_turns(request),
                                                   legacy=request.get(KEY)==LEGACY_CONTRACT,
                                                   anchors=request.get(KEY)==CONTRACT,
                                                   allow_remainder=bool(request.get(REMAINDER_KEY) and not request.get(CROSS_SEGMENT_COUNTS)))
            return True
        except (ValueError,TypeError,KeyError,AttributeError) as exc:
            if strict:raise ValueError('范围返修对白锁定：'+str(exc)) from None
            return False
    ops=value.get('operations')
    if not isinstance(ops,dict):
        # Internal native candidates use list operations only after decoding;
        # public model responses are never allowed to inject that representation.
        if strict:raise ValueError('时间返修必须返回已发放的分组对象。')
        return False
    if set(value)!={'operations'}:
        if strict:raise ValueError('时间返修不得返回造型或其他根字段。')
        return False
    groups=request['payload']['timing_repair_groups']
    expected={_group_key(g):g for g in groups}
    if strict and set(ops)!=set(expected):raise ValueError('时间返修必须返回每个已发放组。')
    turns=_turns(request)
    decoded=[]
    for key,group in expected.items():
        part=ops.get(key)
        try:
            if not isinstance(part,dict) or set(part)!={'replacement'} or not isinstance(part['replacement'],list):
                raise ValueError('组内只允许 replacement。')
            replacement=_decode_group(part['replacement'],group,turns,legacy=request.get(KEY)==LEGACY_CONTRACT,
                                      anchors=request.get(KEY)==CONTRACT,
                                      allow_remainder=bool(request.get(REMAINDER_KEY) and not request.get(CROSS_SEGMENT_COUNTS)))
            start,count=_range_key(group)
            decoded.append({'start_index':start,'delete_count':count,'replacement':replacement})
        except (ValueError,TypeError,KeyError,AttributeError) as exc:
            if strict:raise ValueError(f'时间返修组 {key}：{exc}') from None
    value['operations']=decoded
    value['root_fields']={k:copy.deepcopy(v) for k,v in request['candidate_before_patch'].items() if k!='segments'}
    return True
