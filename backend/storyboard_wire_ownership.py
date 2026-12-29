
"""Provider-side storyboard references; keep saved plans and original TURN IDs stable."""
from .snapshot_copy import copy_data

KEY = 'storyboard_ownership_wire'
LEGACY_CONTRACT = 'R52_SOURCE_OWNED_SHOT_REFERENCES_V1'
CONTRACT = 'R52_SOURCE_OWNED_SPEECH_CHOICES_V2'
PROP_PATCH = 'R52_STORYBOARD_PROP_FIELDS_V1'
CAST_PATCH = 'R52_STORYBOARD_CAST_FIELDS_V1'
FIELD_PATCHES = (PROP_PATCH, CAST_PATCH)
GROUP_KEY = 'storyboard_group_speech_scope'
GROUP_CONTRACT = 'R52_STORYBOARD_GROUP_SPEECH_SCOPE_V1'
OWNED_RULE = (
    '\n整句对白使用turn_ref，source_slice填null，工作台读取该句完整原文。只在确需拆句时，'
    '从该turn_ref的source_boundaries选first_boundary（含）和next_boundary（不含），填写列表索引而不是字符数。'
    '优先preferred_boundary_indices的自然停顿。保持原话、顺序、说话人；不得提前开始后一条、重说或漏接。'
    '画面切到听者或空景时允许原说话人继续发声，听者闭口。'
    'scene_prop_refs只填本镜原文所属场次已发放的choice；scene_prop_directory按场列出，没有时填[]。'
    '不能因同一道具在本集另一场出现、仅被对白提到或以往佩戴而绑定参考图。场次本身漏绑不得由分镜猜补。'
    'speech_pacing_windows是对白分段建议，不是新剧情或硬性场界；先算整段所有对白的合计，再留出动作、换气和停顿。'
    '仅对白就超过10秒，必须在完整句或自然意群处另开一个10秒段；不能靠挪动镜内切点或加速。'
    '不要输出原文、说话人姓名说明、上面的输入目录或内部字符时码。'
)


PLAN_WINDOW_RULE = (
    'speech_pacing_windows 是按原序拼好的参考分组，每组列出 speech_refs 和合计 rough_spoken_seconds。'
    '按 order 依次使用本集唯一的 speech_ref 序列，每项恰好一次。同句的连续意群可放同镜或相邻镜，切镜不停声。按 suggested_groups 预排，每组通常一段，minimum_segments 为分段下限，非同步动作可增段。'
    '先按各组 natural_seconds 自然语速预排，rough_spoken_seconds 为最低发声估算。组内顺序对应 speech_refs。可用于独立动作的时间按10秒减实际发声和停顿算，不能把最低估算当作必须达到的快语速。'
    '按每镜实际台词确定切点，再配合动作微调。同场相邻短组只有在自然语速、换人、停顿和非同步动作合计不超过10秒时才可合并。切换受话人时用对应的连续意群，声音不中断。'
    '单句自然时长超过十秒时优先在完整意群处拆开。原稿 direct_addresses 标明直接呼叫的对象，切镜或第三人称提名不换人。'
    '镜头描述中同名角色或职务统一写本场 PERSON(人物编号)，画外受话人无需入镜。双人问答的 addressee_ref 填对方，原稿自语、群体或对象不明填 null。'
    '例如两句合计11.2秒，移动切点无法缩短声音，应在自然停顿处接到紧邻的新段。'
)

SPEECH_CHOICE_RULE = (
    '\n对白的原文引用字段为speech_ref：在required_dialogue的speech_choices中复制一个已发放的编号；同时按schema填写delivery、voice_stage、voice_gender、voice_evidence_ref、addressee_ref，以及schema允许时的speaker_choice。不要返回原文或原文字符位置；'
    '编号已经对应原说话人和准确原文范围。exact_words和spoken_seconds_floor只用于选择，不要输出或重复朗读。'
    '优先整句，在自然停顿处按完整分句或意群接续。跨镜时相邻镜分别领取同一句连续且不重叠的speech_ref，切到听者闭口反应时原声连贯。'
    '工作台按编号锁定原话、顺序和说话人，同一句沿用同一音色。每个字词只登记一次。'
    '同一句的切点只切画面，听者反应可叠在说话声上；不因编号、换镜或凑时长停半句。句意、原稿明确的犹豫或打断才停，余时拍说完后的结果。按原稿逐句表演，急切、激动、愤怒时可适当加快，悲伤迟疑时保留停顿。source_pace=brisk的估算已计入提速，勿再次压缩或带快下一位。'
    '8.5秒仅作规划参考。每段可自然用满10秒，无须固定留白。合计实际发声与必要停顿，只另计不能同步的动作。'
    '同一句跨切点连续发声时合计可用时长，切镜不停声。其他发言要在对应镜头自然说完。'
    '放不下先移动切点，仍不够就在自然停顿处接到下一段开头，不删词、不抢话。'
)
CHOICE_RULE = SPEECH_CHOICE_RULE + (
    '返修只用各组locked_dialogue_parts或expected_range_dialogue_parts覆盖的原话，不能复制其他组或上下镜的已说内容。'
    'scene_prop_refs只从本镜原文所属场次已发放的scene_prop_directory选择，没有时填[]。'
    '不输出原文、输入目录、字符位置或对白时间码。'
)

def enabled(request):
    return request.get(KEY) in (LEGACY_CONTRACT, CONTRACT)


def choices_enabled(request):
    return request.get(KEY) == CONTRACT


def mark(request):
    request[KEY] = CONTRACT
    request[GROUP_KEY] = GROUP_CONTRACT
    from .storyboard_scene_scope import KEY as SCENE_KEY, CONTRACT as SCENE_CONTRACT
    request[SCENE_KEY]=SCENE_CONTRACT
    return request


def group_choices_enabled(request):
    return choices_enabled(request) and request.get(GROUP_KEY)==GROUP_CONTRACT


def _group_key(start,count):
    return 'GROUP_'+str(start+1)+'_'+str(count)


def expand_group_operations(value,request,*,strict=True):
    # New responses use fixed property keys; older/native list envelopes
    # remain readable. Never ask the model to calculate deletion counts.
    if not group_choices_enabled(request) or not isinstance(value,dict) or not isinstance(value.get('operations'),dict):
        return False
    groups=(request.get('payload') or {}).get('timing_repair_groups') or []
    expected={_group_key(g['start_index'],g['replace_count']):(g['start_index'],g['replace_count']) for g in groups}
    operations=value['operations']
    if strict and set(operations)!=set(expected):raise ValueError('返修必须逐组返回已发放的全部group_key。')
    out=[]
    for key,(start,count) in expected.items():
        item=operations.get(key)
        if isinstance(item,dict) and set(item)=={'replacement'} and isinstance(item['replacement'],list):
            out.append({'start_index':start,'delete_count':count,'replacement':item['replacement']})
        elif strict:raise ValueError(f'返修组{key}只允许返回replacement数组。')
    value['operations']=out
    return True


def _group_choices(request, table):
    if not group_choices_enabled(request):return {}
    groups=(request.get('payload') or {}).get('timing_repair_groups') or []
    if not groups:return {}
    result={}
    for g in groups:
        allowed=[]
        for row in g.get('locked_dialogue_parts',[]):
            ref,a,b=row.get('turn_ref'),row.get('part_start'),row.get('part_end')
            if type(a) is int and type(b) is int:
                allowed.extend(key for key,(owner,lo,hi) in table.items() if owner==ref and a<=lo<hi<=b)
        result[(g['start_index'],g['replace_count'])]=list(dict.fromkeys(allowed))
    return result


def boundaries(turn):
    n = len(turn.get('text') or '')
    from .dialogue_boundaries import spans, subject_gaps, punctuation_cut
    original = turn.get('safe_split_offsets')
    if not isinstance(original, list):
        text = turn.get('text') or ''
        blocked = {i for a,b in spans(text) for i in range(a+1,b)} | subject_gaps(text)
        original = [i for i in range(1,n) if i not in blocked and not punctuation_cut(text,i)]
    return sorted({0,n,*(i for i in original if type(i) is int and 0 < i < n)})


def _scenes(payload):
    return ((payload.get('formal_scene_relationships') or {}).get('episode') or {}).get('scenes') or []


def _scene_for(shot, scenes):
    anchors = set(shot.get('source_paragraph_ids') or ())
    rows = [s for s in scenes if anchors.intersection(s.get('source_paragraph_ids') or ())]
    if len(rows) > 1:
        ref = shot.get('scene_ref')
        rows = [s for s in rows if ref in (s.get('location_refs') or ())]
    return rows[0] if len(rows) == 1 else None


def _prop_table(payload):
    scenes = _scenes(payload)
    issued = {x['asset_id'] for x in payload.get('asset_roster', [])
              if x.get('asset_type') == 'PROP'}
    # An older, incomplete scene table has no per-scene image permit.
    if (not scenes or any(not isinstance(s.get('prop_refs'),list) for s in scenes)
            or ((payload.get('formal_scene_relationships') or {}).get('episode') or {}).get('unresolved')
            or any((payload.get('input_unresolved_hints') or {}).values())):
        return None
    found = {}
    for s in scenes:
        for aid in s['prop_refs']:
            if aid in issued:
                sid = s['scene_id']
                found[sid+'/'+aid] = (sid,aid)
    return found


def _walk(value, visit):
    if isinstance(value, dict):
        visit(value)
        for child in list(value.values()):
            _walk(child,visit)
    elif isinstance(value, list):
        for child in value:
            _walk(child,visit)


def _pacing_windows(payload):
    """Cheap positive suggestions only; never alter or audition source text."""
    from .storyboard_repair import _ordered_speech_estimate
    turns = {t['turn_ref']:t for t in payload.get('required_dialogue', [])}
    if not turns:
        return []
    scene_for = {pid:row['scene_id'] for row in _scenes(payload) for pid in row.get('source_paragraph_ids') or ()}
    def estimate(ref,a,b):
        return _ordered_speech_estimate([{'turn_ref':ref,'part_start':a,'part_end':b}],turns)[2]
    result=[]; first=None; last=None; seconds=0; group=None
    def flush():
        nonlocal first,last,seconds
        if first:
            result.append({'first':first,'through':last,'rough_spoken_seconds':round(seconds,1)})
        first=last=None;seconds=0
    for ref,t in turns.items():
        # Ambiguous screen text is a decision for the API, not another locally judged line.
        if t.get('ambiguous_visual') or t.get('allowed_delivery') == ['visual_only']:
            flush()
            continue
        points=boundaries(t)
        if len(points)<2:continue
        scene=scene_for.get(t.get('source_paragraph_id'))
        if first and group!=scene:flush()
        group=scene
        i=0
        while i<len(points)-1:
            left=points[i]
            end=len(points)-1
            span=estimate(ref,left,points[end])
            pause=.12 if first else 0
            if first and seconds+span+pause>10:
                flush();pause=0
            if span>10:
                fits=[k for k in range(i+1,end) if estimate(ref,left,points[k])<=10]
                preferred=set(t.get('pause_candidate_offsets') or ())
                natural=[k for k in fits if points[k] in preferred and estimate(ref,left,points[k])>=3.5]
                if fits:
                    end=max(natural or fits);span=estimate(ref,left,points[end])
            if first is None:first=[ref,i]
            last=[ref,end];seconds+=span+pause
            i=end
            if i<len(points)-1:flush()
    flush()
    # Single short isolated lines need no extra suggestion.
    return result if len(result)>1 else []


def prepare_outgoing(request, output_format, payload, *, private_schema=False):
    """Return wire-only schema and prompt data. The native save schema is untouched."""
    if not enabled(request):
        return output_format,payload
    result=output_format if private_schema else copy_data(output_format)
    payload=copy_data(payload)
    turns={t['turn_ref']:t for t in payload.get('required_dialogue', [])}
    cuts={ref:boundaries(t) for ref,t in turns.items()}
    props=_prop_table(payload)
    from .storyboard_scene_scope import scopes,apply_schema,pack_example,state_people,restrict_state_schema,project_cast,text_only_props
    scene_scopes=scopes(request)
    omit_prop_states = bool(scene_scopes and text_only_props(request))
    if scene_scopes:
        payload['shot_reference_scopes']=scene_scopes
        issued_bindings={ref for row in scene_scopes for ref in row['binding_refs']}
        people=state_people(payload,issued_bindings)
        # Only catalogued props have state IDs. Ordinary objects stay in the action.
        state_props={ref for row in scene_scopes for ref in row['prop_refs']}
        state_props.update(a['asset_id'] for a in payload.get('asset_roster',[])
                           if a.get('asset_type')=='PROP' and a.get('asset_id'))
        active_looks={b.get('look_ref') for b in payload.get('visual_binding_directory',[])
                      if b.get('binding_ref') in issued_bindings}
        if not request.get('patch_contract'):
            payload['visual_binding_directory']=[b for b in payload.get('visual_binding_directory',[]) if b['binding_ref'] in issued_bindings]
            if isinstance(payload.get('appearance_candidate_binding_refs'),list):
                payload['appearance_candidate_binding_refs']=[r for r in payload['appearance_candidate_binding_refs'] if r in issued_bindings]
        recipients=project_cast(payload,issued_bindings,people)
    choices=choices_enabled(request)
    if choices:
        from .storyboard_speech_choices import issued_menu, plan_capacity
        table,menus,windows=issued_menu(request)
        reverse={value:key for key,value in table.items()}
        if windows:
            payload['speech_pacing_windows']=windows
            if request.get('ordered_phrase_menu'):
                capacity=plan_capacity(turns.values(),windows)
                arr=result.get('json_schema',{}).get('schema',{}).get('properties',{}).get('segments',{})
                if request.get('single_speech_route'):
                    # Allow adjacent short groups to share a segment, without
                    # lowering the speech budget to the fastest possible reading.
                    natural_tenths=sum(round(10*g.get('natural_seconds',0)) for g in windows)
                    capacity['minimum_segments']=max(capacity['minimum_segments'],(natural_tenths+99)//100)
                minimum=max(arr.get('minItems',1),capacity['minimum_segments'])
                if arr and minimum<=arr.get('maxItems',minimum):
                    arr['minItems']=minimum
                payload['speech_plan_capacity']=capacity
    elif not request.get('patch_contract'):
        windows=_pacing_windows(payload)
        if windows:payload['speech_pacing_windows']=windows
    if props is not None and not scene_scopes:
        payload['scene_prop_directory']=[{'choice':key,'scene_id':sid,'prop_ref':aid}
                                         for key,(sid,aid) in props.items()]
    for turn in turns.values():
        if choices:
            turn['speech_choices']=menus.get(turn['turn_ref'],[])
            for k in ('safe_split_offsets','pause_candidate_offsets','whole_part','char_length','offset_unit'):
                turn.pop(k,None)
        else:
            points=cuts[turn['turn_ref']]
            turn['source_boundaries']=points
            turn['preferred_boundary_indices']=[points.index(p) for p in turn.get('pause_candidate_offsets',[]) if p in points]
            for k in ('safe_split_offsets','pause_candidate_offsets','whole_part'):
                turn.pop(k,None)

    def schema_node(node):
        fields=node.get('properties') or {}
        if scene_scopes:
            if 'person_states' in fields or 'prop_states' in fields:
                restrict_state_schema(fields,people,state_props)
                if omit_prop_states and 'prop_states' in fields:
                    fields.pop('prop_states')
                    node['required'] = [k for k in node.get('required',[]) if k!='prop_states']
            listeners=fields.get('addressee_ref',{})
            if recipients is not None and 'enum' in listeners:
                kept=[ref for ref in listeners['enum'] if ref is None or ref in recipients]
                if kept:listeners['enum']=kept
            evidence=fields.get('voice_evidence_ref',{})
            if people is not None and None not in active_looks and 'enum' in evidence:
                # Keep original paragraph, speaker and voice references even off camera.
                kept=[ref for ref in evidence['enum']
                      if not str(ref).startswith('LOOK_') or ref in active_looks]
                if kept:evidence['enum']=kept
        if scene_scopes and not request.get('patch_contract') and 'appearance_candidates' in fields:
            arr=fields['appearance_candidates']
            bind=arr.get('items',{}).get('properties',{}).get('binding_ref',{})
            if 'enum' in bind:
                values=[r for r in bind['enum'] if r in issued_bindings]
                if values:bind['enum']=values
                else:bind.pop('enum',None);arr['maxItems']=0;arr['minItems']=0
        if {'turn_ref','part_start','part_end'} <= fields.keys():
            if choices:
                allowed=fields.get('turn_ref',{}).get('enum')
                issued_speech=[k for k,(ref,_,_) in table.items() if allowed is None or ref in allowed]
                for k in ('turn_ref','part_start','part_end'):
                    fields.pop(k);node['required'].remove(k)
                fields['speech_ref']={'type':'string','enum':issued_speech or ['NO_SPEECH_AVAILABLE'],
                    'description':'Copy one issued speech_ref; exact source and speaker are resolved locally.'}
                node['required'].append('speech_ref')
            else:
                bound={'type':'integer','minimum':0,'maximum':max((len(p)-1 for p in cuts.values()),default=0)}
                split={'type':'object','properties':{'first_boundary':dict(bound),'next_boundary':dict(bound)},
                       'required':['first_boundary','next_boundary'],'additionalProperties':False}
                for k in ('part_start','part_end'):
                    fields.pop(k);node['required'].remove(k)
                fields['source_slice']={'anyOf':[{'type':'null'},split],
                    'description':'null for a whole source turn; otherwise a half-open interval in that turn source_boundaries list indices'}
                node['required'].append('source_slice')
        if scene_scopes and {'prop_refs','scene_ref','source_paragraph_ids','visible_characters'} <= fields.keys():
            apply_schema(node,scene_scopes)
        elif props is not None and {'prop_refs','scene_ref','source_paragraph_ids'} <= fields.keys():
            prop=fields.pop('prop_refs');node['required'].remove('prop_refs')
            prop['items']={'type':'string'}
            if props:
                prop['items']['enum']=list(props)
            else:
                prop['maxItems']=0
            prop['description']='Use only the issued prop choice for this shot source scene, or []'
            fields['scene_prop_refs']=prop
            node['required'].append('scene_prop_refs')
    _walk(result,schema_node)
    group_choices=_group_choices(request,table) if choices else {}
    if group_choices:
        # Do not let one independent repair group borrow another group's
        # allowed dialogue. Each operation variant owns a distinct enum.
        ops=result['json_schema']['schema']['properties']['operations']
        base=ops['items'];variants={}
        groups=payload['timing_repair_groups']
        by_key={ (g['start_index'],g['replace_count']):g for g in groups }
        show={row['speech_ref']:{**row,'turn_ref':ref}
              for ref,rows in menus.items() for row in rows}
        for (start,count),allowed in group_choices.items():
            variant=copy_data(base)
            for field in ('start_index','delete_count'):
                variant['properties'].pop(field,None)
                if field in variant['required']:variant['required'].remove(field)
            g=by_key[start,count]
            replacement=variant['properties']['replacement']
            replacement['minItems']=max(replacement.get('minItems',1),g.get('minimum_replacement_segments',1))
            def restrict(node):
                fields=node.get('properties') or {}
                if 'speech_ref' in fields:
                    permitted=[key for key in fields['speech_ref']['enum'] if key in allowed]
                    fields['speech_ref']['enum']=permitted or ['NO_SPEECH_AVAILABLE']
                if node.get('type')=='array' and not allowed and 'speech_ref' in (node.get('items',{}).get('properties') or {}):
                    node['maxItems']=0
            _walk(variant,restrict)
            key=_group_key(start,count);variants[key]=variant
            g['group_key']=key
            g['speech_choices']=[show[key] for key in allowed]
            from .storyboard_speech_choices import recommended_sequence
            frozen_group=next(x for x in request['payload']['timing_repair_groups'] if (x['start_index'],x['replace_count'])==(start,count))
            g['recommended_speech_sequence']=recommended_sequence(frozen_group['locked_dialogue_parts'],
                {k:table[k] for k in allowed},request['payload']['required_dialogue'])
        result['json_schema']['schema']['properties']['operations']={
            'type':'object','properties':variants,'required':list(variants),'additionalProperties':False,
            'description':'Exactly one replacement for every issued group_key. The key fixes the original deletion range.'}
        # The global source ledger is context; actual choices are supplied
        # once, under the respective group.
        for turn in turns.values():turn.pop('speech_choices',None)
    if choices and request.get('patch_contract')=='R52_STORYBOARD_RANGE_REPAIR_V1':
        budget=(payload.get('range_pacing_budget') or {}).get('minimum_replacement_segments')
        replacement=result['json_schema']['schema']['properties'].get('replacement')
        if type(budget) is int and replacement is not None:
            replacement['minItems']=max(replacement.get('minItems',1),budget)
    def examples(node):
        if {'turn_ref','part_start','part_end'} <= node.keys():
            ref=node['turn_ref']; got=cuts.get(ref,[])
            a=node.pop('part_start');b=node.pop('part_end')
            if choices:
                node.pop('turn_ref')
                node['speech_ref']=reverse.get((ref,a,b),'CONTEXT_OR_INVALID_OLD_RANGE_DO_NOT_RETURN')
            elif got and (a,b)==(0,got[-1]):
                node['source_slice']=None
            else:
                node['source_slice']={'first_boundary':got.index(a) if a in got else None,
                                      'next_boundary':got.index(b) if b in got else None}
        if scene_scopes and {'prop_refs','scene_ref','source_paragraph_ids','visible_characters'} <= node.keys():
            pack_example(node,scene_scopes)
        elif props is not None and {'prop_refs','scene_ref','source_paragraph_ids'} <= node.keys():
            scene=_scene_for(node,_scenes(payload))
            old=node.pop('prop_refs')
            node['scene_prop_refs']=[choice for choice,(sid,aid) in props.items()
                                     if scene and scene['scene_id']==sid and aid in old]
    if request.get('patch_contract'):
        for key in ('candidate','candidate_segment','affected_segments','next_segment','preceding_segment',
                    'previous_final_shot','zero_duration_shot','timing_repair_groups',
                    'expected_range_dialogue_parts','expected_segment_dialogue_parts','locked_dialogue_parts',
                    'locked_dialogue_parts_by_segment','previous_dialogue_parts','following_dialogue_parts'):
            if key in payload:_walk(payload[key],examples)
    return result,payload


def normalize(value, request, *, strict=True):
    """Expand derived offsets and prop permits without altering text or shot timing."""
    if not enabled(request):
        return False
    payload=request.get('payload') or {}
    original=(request.get('original_request') or {}).get('payload') or {}
    source={t['turn_ref']:t for t in original.get('required_dialogue', [])}
    source.update({t['turn_ref']:t for t in payload.get('required_dialogue', [])})
    props=_prop_table(original or payload)
    from .storyboard_scene_scope import scopes,expand as expand_scene,matched_scenes
    scene_scopes=scopes(request)
    from .storyboard_locked_pacing import expand as expand_pacing
    changed=expand_pacing(value,request,strict=strict)
    choice_mode=choices_enabled(request)
    if choice_mode:
        from .storyboard_speech_choices import menu,issued_menu
        if request.get('ordered_phrase_menu') and not request.get('patch_contract'):
            table,_,_=issued_menu(request)
        else:
            table,_,_=menu(request)
        group_choices=_group_choices(request,table)
        changed=expand_group_operations(value,request,strict=strict) or changed
        if strict and group_choices and isinstance(value,dict) and isinstance(value.get('operations'),list):
            for op in value['operations']:
                if not isinstance(op,dict):continue
                key=(op.get('start_index'),op.get('delete_count'))
                allowed=group_choices.get(key)
                if allowed is None:continue  # native operation validator reports invalid group
                found=[]
                def check_group(row):
                    if 'speech_ref' in row:found.append(row['speech_ref'])
                _walk(op,check_group)
                bad=[x for x in found if x not in allowed]
                if bad:raise ValueError(f'对白引用不属于返修组（起始段{key[0]+1}）：{bad[0]}。')
    def convert(node):
        nonlocal changed
        if 'shot_references' in node:
            changed=expand_scene(node,scene_scopes,strict=strict) or changed
        if choice_mode and 'speech_ref' in node:
            key=node.pop('speech_ref')
            if any(k in node for k in ('turn_ref','part_start','part_end','source_slice')):
                raise ValueError('对白同时返回了speech_ref和旧范围字段。')
            part=table.get(key) if isinstance(key,str) else None
            if not part:
                if strict:raise ValueError(f'对白引用未发放：{key}。')
                node.update(turn_ref='INVALID_SPEECH_REF',part_start=-1,part_end=-1)
            else:
                ref,a,b=part;node.update(turn_ref=ref,part_start=a,part_end=b)
            changed=True
        if 'source_slice' in node and 'turn_ref' in node:
            if choice_mode and strict:raise ValueError('对白使用了旧数字切点；本次仅接受speech_ref。')
            part=node.pop('source_slice');ref=node['turn_ref']
            if any(k in node for k in ('part_start','part_end')):
                raise ValueError('对白同时返回了旧字符范围和新source_slice。')
            t=source.get(ref);points=boundaries(t) if t is not None else []
            begin=part.get('first_boundary') if isinstance(part,dict) else None
            end=part.get('next_boundary') if isinstance(part,dict) else None
            if points and part is None:
                lo,hi=0,points[-1]
            elif (points and isinstance(part,dict) and set(part)=={'first_boundary','next_boundary'}
                    and type(begin) is int and type(end) is int and 0<=begin<end<len(points)):
                lo,hi=points[begin],points[end]
            elif strict:
                raise ValueError(f'对白切点无效：{ref} 的source_slice {part} 不在这句已发放的边界内。')
            else:
                lo,hi=-1,-1
            node.update(part_start=lo,part_end=hi)
            changed=True
        if 'scene_prop_refs' in node and 'scene_ref' in node:
            chosen=node.pop('scene_prop_refs')
            if 'prop_refs' in node or not isinstance(chosen,list):
                raise ValueError('镜头道具引用同时返回了两套格式或不是数组。')
            evidence=original or payload
            scene=_scene_for(node,_scenes(evidence))
            shared=matched_scenes(node,evidence)
            out=[]
            for choice in chosen:
                pair=(props or {}).get(choice) if isinstance(choice,str) else None
                shared_ok=bool(pair and len(shared)>1 and pair[0] in {s['scene_id'] for s in shared}
                               and all(pair[1] in (s.get('prop_refs') or []) for s in shared))
                if not pair or (not shared_ok and (not scene or scene['scene_id']!=pair[0])):
                    if strict:
                        where=scene['scene_id'] if scene else '未唯一定位场次'
                        raise ValueError(f'场次道具绑定冲突：{choice}不属于本镜原文场次{where}。')
                    if not pair:
                        out.append(choice if isinstance(choice,str) else 'INVALID_PROP_CHOICE')
                        continue
                if pair[1] not in out:out.append(pair[1])
                elif strict:raise ValueError('镜头重复引用同一道具。')
            node['prop_refs']=out
            changed=True
    _walk(value,convert)
    return changed
