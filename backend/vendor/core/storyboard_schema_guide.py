"""Pure, schema-derived output grammar and structural example; no story data."""
from copy import deepcopy
import hashlib
import json
import math
import re


def _json(value, *, pretty=False):
    return json.dumps(value, ensure_ascii=False, sort_keys=not pretty,
                      separators=None if pretty else (',', ':'), indent=2 if pretty else None,
                      allow_nan=False)


def _hash(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _types(node):
    result=node.get('type', [])
    return [result] if isinstance(result,str) else list(result)


def _sample(node, variant=0):
    if 'const' in node:return deepcopy(node['const'])
    if 'enum' in node:
        values=node['enum']
        if not values:raise ValueError('Cannot demonstrate an empty schema enum')
        if None in values and variant==0:return None
        nonnull=[x for x in values if x is not None]
        return deepcopy(nonnull[variant % len(nonnull)] if nonnull else None)
    if 'anyOf' in node:
        choices=node['anyOf']
        return _sample(next((x for x in choices if _types(x)!=['null']),choices[0]),variant)
    kinds=_types(node)
    if 'null' in kinds:return None
    kind=kinds[0] if kinds else None
    if kind=='object':
        props=node['properties']
        result={key:_sample(child,variant) for key,child in props.items()}
        # Numeric paired endpoints are taken from this actual schema object,
        # never from a separately maintained storyboard field template.
        if 'start' in props and 'end' in props:
            a,b=props['start'],props['end']
            if set(_types(a))<= {'number','integer'} and set(_types(b))<= {'number','integer'}:
                starts=a.get('enum',[a.get('const',a.get('minimum',0))])
                ends=b.get('enum',[b.get('const',b.get('maximum',10))])
                pairs=[(x,y) for x in starts for y in ends if type(x) in (int,float) and type(y) in (int,float) and x<y]
                if not pairs:raise ValueError('Schema has no increasing endpoint example')
                result['start'],result['end']=pairs[0]
        return result
    if kind=='array':
        if node.get('maxItems')==0:return []
        count=max(1,node.get('minItems',0))
        if count>node.get('maxItems',count):raise ValueError('Schema array bounds conflict')
        return [_sample(node['items'],i) for i in range(count)]
    if kind=='string':
        text='EXAMPLE_ONLY' if variant==0 else 'EXAMPLE_ONLY_'+str(variant)
        if len(text)<node.get('minLength',0):text+='_'*(node['minLength']-len(text))
        if node.get('maxLength') is not None:text=text[:node['maxLength']]
        return text
    if kind in ('number','integer'):
        value=node.get('minimum',0)
        if kind=='integer':value=math.ceil(value)
        if value>node.get('maximum',value):raise ValueError('Schema numeric bounds conflict')
        return value
    if kind=='boolean':return False
    raise ValueError('Unsupported structural example schema type')


MULTI_SHOT_EXAMPLE='ten_second_multi_shot_v1'
BINDING_EXAMPLE='legal_binding_multi_shot_v1'
ORDERED_TURN_EXAMPLE='ordered_source_turn_parts_v1'

def _multi_shot_example(example,schema):
    """Expand the existing schema-generated shot, never a second field tree."""
    result=deepcopy(example)
    segment_node=schema['properties']['segments']['items']['properties']['segment']
    shot_array=segment_node['properties']['shots'];shot_node=shot_array['items']
    if shot_array.get('maxItems',3)<3 or shot_array.get('minItems',0)>3:
        raise ValueError('Schema cannot show the requested three-shot example')
    segment=result['segments'][0]['segment'];prototype=deepcopy(segment['shots'][0])
    start,end=prototype['start'],prototype['end']
    if not(type(start)in(int,float)and type(end)in(int,float)and start<end):
        raise ValueError('Schema cannot show increasing multi-shot endpoints')
    endpoints=[start,start+(end-start)*.3,start+(end-start)*.65,end]
    if all(_types(shot_node['properties'][key])==['integer']for key in('start','end')):
        endpoints=[start,math.floor(endpoints[1]),math.floor(endpoints[2]),end]
    if not all(a<b for a,b in zip(endpoints,endpoints[1:])):
        raise ValueError('Schema interval cannot show three purposeful shots')
    shots=[]
    for index,(a,b)in enumerate(zip(endpoints,endpoints[1:])):
        shot=deepcopy(prototype);shot['start']=a;shot['end']=b
        if index==0:
            shot['dialogue']=shot['dialogue'][:1]
            for line in shot['dialogue']:
                x,y=round(a+(b-a)*.2,12),round(a+(b-a)*.8,12)
                line_node=shot_node['properties']['dialogue']['items']['properties']
                if all(_types(line_node[k])==['integer']for k in('start','end')):x,y=math.ceil(x),math.floor(y)
                if not a<=x<y<=b:raise ValueError('Schema cannot show one in-shot dialogue span')
                line['start'],line['end']=x,y
        else:shot['dialogue']=[]
        # Only replace unrestricted structural placeholder prose. All IDs,
        # object keys and item shapes still come from the actual Schema.
        if shot.get('video_direction')=='EXAMPLE_ONLY':
            shot['video_direction']=('EXAMPLE_ONLY: Establish the ongoing action in the supplied scene.'if index==0 else 'EXAMPLE_ONLY: Cut to the next purposeful view of the same ongoing action and scene.')
        shots.append(shot)
    segment['shots']=shots
    return result


def _binding_example(example,schema,directory,facts):
    """Use one issued legal pair and scene, not independently sampled enums."""
    if not isinstance(directory,dict) or not isinstance(facts,dict):
        raise ValueError('Legal binding example requires its actual directory and source facts')
    result=_multi_shot_example(example,schema)
    segment=result['segments'][0]['segment']
    segment['video_prompt_fields']['summary']='[reference generation] EXAMPLE_ONLY: Preserve the selected legal reference identities.'
    segment['video_prompt_fields']['non_diegetic_music']='N/A'
    node=schema['properties']['segments']['items']['properties']['segment']['properties']
    shot_node=node['shots']['items']['properties']
    visible_node=shot_node['visible_characters']
    eligible={row['binding_ref']:row for row in directory['eligible_bindings']}
    issued=set(visible_node['items']['properties']['binding_ref'].get('enum',[]))
    rows=[row for ref,row in eligible.items() if ref in issued]
    line_node=shot_node['dialogue']['items']['properties']
    speaker_ids=set(line_node['speaker_ref'].get('enum',[]))
    required=[row for row in facts.get('required_dialogue',[]) if row['speaker_ref'] in speaker_ids]
    chosen=None;demonstration=None
    for line in required:
        matches=[row for row in rows if row['person_ref']==line['speaker_ref']]
        if matches:
            chosen=matches[0];demonstration=line;break
        if line.get('voice_mode')!='spoken' and demonstration is None:demonstration=line
    if chosen is None and rows:chosen=rows[0]
    selected=[chosen] if chosen else []
    if chosen:
        other=[row for row in rows if row['person_ref']!=chosen['person_ref']]
        def cross_number(row):
            person_number=re.search(r'(\d+)$',row['person_ref'])
            look_number=re.search(r'(\d+)$',row['look_ref'] or '')
            return bool(person_number and look_number and person_number[0]!=look_number[0])
        if other:selected.append(next((row for row in other if cross_number(row)),other[0]))
    assets={row['asset_id']:row for row in facts.get('asset_roster',[])}
    scene_ids=set(shot_node['scene_ref'].get('enum',[]))
    scenes=[row for row in facts.get('source_scene_roster',[]) if row['scene_ref'] in scene_ids]
    if demonstration is not None:
        preferred=[row for row in scenes if demonstration.get('source_paragraph_id') in row.get('source_paragraph_ids',[])]
        if preferred:scenes=preferred
    if not scenes:raise ValueError('Legal binding example has no actual issued scene')
    scene=next((row for row in scenes if assets.get(row['scene_ref'],{}).get('asset_type')=='LOCATION'),scenes[0])
    location=assets.get(scene['scene_ref'],{}).get('asset_type')=='LOCATION'
    if chosen is None and not location:raise ValueError('Legal binding example has no actual visual reference')
    for index,shot in enumerate(segment['shots']):
        shot['visible_characters']=[{'binding_ref':row['binding_ref']} for row in selected]
        shot['scene_ref']=scene['scene_ref'];shot['scene_image_required']=location
        if not location:shot['shot_scale']='close_up'
        shot['prop_refs']=[]
        anchors=[pid for pid in scene.get('source_paragraph_ids',[]) if pid in shot_node['source_paragraph_ids']['items'].get('enum',[])]
        if anchors:shot['source_paragraph_ids']=anchors[:1]
        shot['video_direction']=('EXAMPLE_ONLY: Establish' if index==0 else 'Cut to EXAMPLE_ONLY:')+' the same supplied scene'+(' with '+' and '.join(row['binding_ref'] for row in selected) if selected else '')+'.'
        if index==0 and demonstration is not None:
            shot['dialogue']=shot['dialogue'][:1]
            for line in shot['dialogue']:
                line['speaker_ref']=demonstration['speaker_ref'];line['voice_mode']=demonstration['voice_mode']
                if 'source_paragraph_id' in line:line['source_paragraph_id']=demonstration['source_paragraph_id']
        else:shot['dialogue']=[]
    state=segment['end_state']
    if 'scene_ref' in state:state['scene_ref']=scene['scene_ref']
    if 'person_states' in state:
        if chosen:
            prototype=state['person_states'][0]
            state['person_states']=[dict(deepcopy(prototype),person_ref=row['person_ref']) for row in selected]
        else:state['person_states']=[]
    candidate_node=schema['properties']['appearance_candidates']
    candidates=set(candidate_node['items']['properties']['binding_ref'].get('enum',[]))
    available=[row for row in selected if row['binding_ref'] in candidates and row['look_ref'] is not None]
    result['appearance_candidates']=[{'binding_ref':row['binding_ref'],'text_description':'EXAMPLE_ONLY: One fixed appearance for this selected legal binding.'} for row in available] if candidate_node.get('maxItems')!=0 else []
    # Technical example consistency only, not episode action/source coverage.
    for shot in segment['shots']:
        visible=[eligible[row['binding_ref']] for row in shot['visible_characters']]
        if any(row['binding_ref'] not in issued for row in visible):raise ValueError('Example uses an unissued binding')
        for row in visible:
            if directory['owned_look_refs'][row['person_ref']] and row['look_ref'] is None:raise ValueError('Example discards an owned LOOK')
        if shot['scene_ref']!=scene['scene_ref'] or shot['scene_image_required']!=location:raise ValueError('Example scene selection diverged')
        if any(line['voice_mode']=='spoken' and line['speaker_ref'] not in {row['person_ref'] for row in visible} for line in shot['dialogue']):
            raise ValueError('Example visible spoken owner has no selected legal binding')
    return result


def _ordered_turn_example(example,schema,directory,facts,ledger):
    """Show consecutive real turn parts; sample times are illustrative only."""
    if not isinstance(directory,dict) or not isinstance(facts,dict) or not isinstance(ledger,dict):
        raise ValueError('Ordered example requires the actual binding directory/source turn ledger')
    turns=ledger['turns'];by_ref=ledger['by_ref']
    result=deepcopy(example);prototype=deepcopy(result['segments'][0]);segment_node=schema['properties']['segments']['items']['properties']['segment']['properties']
    shot_node=segment_node['shots']['items']['properties'];shot_prototype=deepcopy(prototype['segment']['shots'][0])
    scopes={row['person_ref']:row.get('visual_scope')for row in facts.get('person_roster',[])}
    eligible=[row for row in directory['eligible_bindings']if scopes.get(row['person_ref'])!='VOICE_ONLY'];assets={row['asset_id']:row for row in facts.get('asset_roster',[])}
    scenes=facts.get('source_scene_roster',[])
    if not scenes:raise ValueError('Ordered example needs an actual issued scene')
    containers=3 if len(turns)>3 else 2
    parts=[[[]for _ in range(3)]for _ in range(containers)]
    def add(ci,si,turn,a,b):parts[ci][si].append((turn,a,b))
    if turns:
        turn=turns[0];length=turn['char_length']
        count=min(4,length);ends=[length*i//count for i in range(count+1)]
        places=([(0,0)]if count==1 else[(0,0),(1,0)]if count==2 else[(0,0),(0,2),(1,0)]if count==3 else[(0,0),(0,1),(0,2),(1,0)])
        for (ci,si),lo,hi in zip(places,ends,ends[1:]):add(ci,si,turn,lo,hi)
    for turn,(ci,si)in zip(turns[1:4],((1,1),(1,2),(2,0))):add(ci,si,turn,0,turn['char_length'])
    expansion=[];used=[];result['segments']=[]
    for ci in range(containers):
        item=deepcopy(prototype);segment=item['segment'];segment['shots']=[]
        segment['video_prompt_fields']['summary']='[reference generation] EXAMPLE_ONLY: Ordered source-turn part structure; sample seconds are illustrative.'
        segment['video_prompt_fields']['non_diegetic_music']='N/A';state_people=[]
        for si,(a,b)in enumerate(((0,3),(3,6.5),(6.5,10))):
            shot=deepcopy(shot_prototype);shot['start']=a;shot['end']=b;shot['dialogue']=[]
            current=parts[ci][si];turn=current[0][0]if current else None
            matches=[row for row in eligible if turn and row['person_ref']==turn['speaker_ref']]
            selected=matches[:1] if matches else eligible[:1]
            if selected:
                other=next((row for row in eligible if row['person_ref']!=selected[0]['person_ref']),None)
                if other:selected.append(other)
            pid=turn['source_paragraph_id']if turn else None
            matching=[row for row in scenes if pid in row.get('source_paragraph_ids',[])]if pid else[]
            options=matching or scenes;scene=next((row for row in options if assets.get(row['scene_ref'],{}).get('asset_type')=='LOCATION'),options[0])
            location=assets.get(scene['scene_ref'],{}).get('asset_type')=='LOCATION'
            if not selected and not location:raise ValueError('Ordered example has no real visual reference')
            shot['scene_ref']=scene['scene_ref'];shot['scene_image_required']=location
            if not location:shot['shot_scale']='close_up'
            shot['visible_characters']=[{'binding_ref':row['binding_ref']}for row in selected];shot['prop_refs']=[]
            anchors=[p for p in scene.get('source_paragraph_ids',[])if p in shot_node['source_paragraph_ids']['items'].get('enum',[])]
            if anchors:shot['source_paragraph_ids']=anchors[:1]
            shot['video_direction']=('EXAMPLE_ONLY: Establish'if si==0 else'Cut to EXAMPLE_ONLY:')+' the supplied scene'+(' with '+' and '.join(row['binding_ref']for row in selected)if selected else'')+'.'
            shot['description']='结构示例：原角色与同场景镜头，不是剧情答案。'
            for row in selected:
                if row['binding_ref']not in used:used.append(row['binding_ref'])
                if row['person_ref']not in state_people:state_people.append(row['person_ref'])
            for source,lo,hi in current:
                delivery='off_screen'if source['voice_mode']=='spoken'and not any(row['person_ref']==source['speaker_ref']for row in selected)else'source'
                line={'turn_ref':source['turn_ref'],'part_start':lo,'part_end':hi,'delivery':delivery,
                      'start':a,'end':b}
                dialogue_schema=schema['properties']['segments']['items']['properties']['segment']['properties']['shots']['items']['properties']['dialogue']['items']
                if 'speaker_choice' in dialogue_schema.get('properties',{}):line['speaker_choice']=None
                shot['dialogue'].append(line)
                expansion.append({'segment_index':ci,'shot_index':si,**deepcopy(line),'source_paragraph_id':source['source_paragraph_id'],
                    'speaker_ref':source['speaker_ref'],'source_voice_mode':source['voice_mode'],'text':source['text'][lo:hi]})
            segment['shots'].append(shot)
        state=segment['end_state'];person_prototype=deepcopy(state['person_states'][0])if state['person_states']else None
        state['person_states']=[dict(deepcopy(person_prototype),person_ref=ref)for ref in state_people]if person_prototype else[]
        result['segments'].append(item)
    candidate_node=schema['properties']['appearance_candidates'];issued=set(candidate_node['items']['properties']['binding_ref'].get('enum',[]))
    result['appearance_candidates']=[{'binding_ref':ref,'text_description':'EXAMPLE_ONLY: One fixed appearance master for this issued binding.'}for ref in used if ref in issued]
    # Proof of the example's ordered prefix only, never production coverage.
    cursor_index=0;cursor_offset=0
    for row in expansion:
        turn=by_ref[row['turn_ref']]
        if turn!=turns[cursor_index]or row['part_start']!=cursor_offset or row['text']!=turn['text'][row['part_start']:row['part_end']]:
            raise ValueError('Ordered example diverged from its immutable source-turn prefix')
        if row['delivery']not in turn['allowed_delivery']:raise ValueError('Ordered example delivery changes source category')
        cursor_offset=row['part_end']
        if cursor_offset==turn['char_length']:cursor_index+=1;cursor_offset=0
    return result,expansion


def checked_example(schema, *, validate, example_style=None, binding_directory=None, source_facts=None, turn_ledger=None, h3_director_example=False):
    """Keep the sample and source checks even for an intermediate, unrendered schema."""
    example=_sample(schema);turn_expansion=None
    if example_style is not None:
        if example_style==MULTI_SHOT_EXAMPLE:example=_multi_shot_example(example,schema)
        elif example_style==BINDING_EXAMPLE:example=_binding_example(example,schema,binding_directory,source_facts)
        elif example_style==ORDERED_TURN_EXAMPLE:example,turn_expansion=_ordered_turn_example(example,schema,binding_directory,source_facts,turn_ledger)
        else:raise ValueError('Unknown schema example style')
    if h3_director_example:
        from storyboard_r47_h3_prompt import align_grammar_example
        example=align_grammar_example(example)
    validate(example,schema)
    return example,turn_expansion


def build(response_format, *, validate, example_style=None, binding_directory=None, source_facts=None, turn_ledger=None, h3_director_example=False, fields_only=False):
    """Produce a complete visible grammar from the exact provider parameter.

    `validate` is the caller's existing Schema checker, not a second validator.
    This validates JSON structure, not the example's fictional source coverage,
    dialogue, wardrobe/reference relationships, or production acceptance.
    """
    frozen=response_format if fields_only else deepcopy(response_format)
    schema=frozen['json_schema']['schema']
    rows=[];enum_sets=[];enum_lookup={}
    def enum_label(values):
        key=_json(values)
        if len(values)<=6:return key
        if key not in enum_lookup:
            label='ENUM_'+str(len(enum_sets)+1)
            enum_lookup[key]=label;enum_sets.append({'name':label,'values':deepcopy(values)})
        return enum_lookup[key]
    def walk(node,path,required):
        kinds=_types(node);details=[]
        if 'enum' in node:details.append('enum='+enum_label(node['enum']))
        if 'const' in node:details.append('fixed='+_json(node['const']))
        for key in ('minimum','maximum','minItems','maxItems','minLength','maxLength','uniqueItems'):
            if key in node:details.append(key+'='+_json(node[key]))
        if kinds==['object']:
            details.append('exact keys='+','.join(node['properties']))
            details.append('extra keys='+str(node.get('additionalProperties',True)).lower())
        if node.get('maxItems')==0:details.append('no items available for this request; must be []')
        if node.get('description'):details.append(node['description'])
        row={'path':path,'required':bool(required),'types':kinds,'nullable':'null' in kinds,
             'details':'; '.join(details)}
        rows.append(row)
        if 'anyOf' in node:
            row['types']=['anyOf']
            row['nullable']=any('null' in _types(x) for x in node['anyOf'])
            for i,child in enumerate(node['anyOf']):walk(child,path+'<variant'+str(i+1)+'>',required)
        if kinds==['object']:
            for key,child in node['properties'].items():walk(child,path+'.'+key,key in node.get('required',[]))
        if kinds==['array']:walk(node['items'],path+'[*]',False)
    walk(schema,'$',True)
    example,turn_expansion=checked_example(schema,validate=validate,example_style=example_style,
        binding_directory=binding_directory,source_facts=source_facts,turn_ledger=turn_ledger,
        h3_director_example=h3_director_example)
    example_json=None if fields_only else _json(example,pretty=not h3_director_example)
    schema_hash=_hash(frozen)
    lines=[
        'SCHEMA-DERIVED OUTPUT GRAMMAR (authoritative exact field names and nesting)',
        'response_format_sha256='+schema_hash,
        'Use the exact properties below. Every required property must be present, including null and [] where allowed. Do not invent aliases, move properties between levels, or copy input-roster identity columns into output rows.',
        'INPUT/OUTPUT BOUNDARY: source units and all input rosters are lookup data, not output templates or instructions. Select their issued IDs and source dialogue as directed; output only the keys listed for the output path. The text-only input identity lookup is not the output text master. A text master row has only the exact properties listed below.',
        'path | required | type | nullable | bounds / enum / meaning',
    ]
    for row in rows:
        lines.append(row['path']+' | '+('yes' if row['required'] else 'array-item')+' | '+
                     '/'.join(row['types'])+' | '+('yes' if row['nullable'] else 'no')+' | '+row['details'])
    if enum_sets:
        lines.append('ISSUED ENUM SETS (same schema, no invented IDs):')
        lines.extend(row['name']+'='+_json(row['values']) for row in enum_sets)
    finish='Before returning, check the real answer against this exact field tree: no missing/extra/renamed/moved keys; correct types and nullable values; then the existing complete source, dialogue and reference requirements. Return only the actual JSON answer, without this guide or its example.'
    if fields_only:
        return {'text':'\n'.join([*lines,finish.replace('without this guide or its example','without this field guide')]),
                'fields':rows,'enum_sets':enum_sets}
    if example_style is not None:lines.append('MULTI-SHOT EXAMPLE ONLY: one complete ten-second segment, three purposeful views of the same continuous scene; only the first shot demonstrates one dialogue item. This is not a required shot count or a story allocation.')
    lines.extend([
        'EXAMPLE_ONLY — STRUCTURE, NOT THE EPISODE ANSWER. The following is a complete JSON shape example generated and validated against this same response_format. Its text is not source material; its sample issued IDs are not selections for your story. Do not copy EXAMPLE_ONLY text, sample dialogue, IDs, shot count or timing into the answer. Generate the real complete episode from the input data and the generation rules. The example claims no dialogue/source/reference acceptance.',
        'Nullable properties are explicitly null in the example; their non-null issued alternatives remain listed in the field table. Every available object-array shape is expanded; maxItems=0 arrays must be empty and their item fields are still listed above.',
        'BEGIN_EXAMPLE_ONLY_JSON',example_json,'END_EXAMPLE_ONLY_JSON',
        finish,
    ])
    if example_style==BINDING_EXAMPLE:
        lines=[line.replace('Nullable properties are explicitly null in the example; their non-null issued alternatives remain listed in the field table.','Nullable properties use a legal value from the actual binding/scene facts; null is demonstrated only where that actual binding permits it.') for line in lines]
        lines=[line.replace('only the first shot demonstrates one dialogue item.','the first shot demonstrates one dialogue item when an eligible source speaker is available.') for line in lines]
        lines.append('LEGAL-BINDING EXAMPLE CHECK: selected binding_ref rows come from this request\'s eligible binding directory; ownership/LOOK pairing, scene/image availability and any demonstrated visible speaker agree. This checks example consistency only; it is not a plot, motion, pacing or production verdict.')
    if example_style==ORDERED_TURN_EXAMPLE:
        lines=[line for line in lines if not line.startswith('MULTI-SHOT EXAMPLE ONLY:')]
        lines=[line.replace('Nullable properties are explicitly null in the example; their non-null issued alternatives remain listed in the field table.','Visual identities use actual eligible binding_ref rows; the example does not manufacture a null LOOK.')for line in lines]
        lines.append('ORDERED-TURN EXAMPLE ONLY: illustrative ten-second containers show an ordered source-turn prefix. Where the actual first turn is long enough to divide, its consecutive parts span the full first ten-second container and continue into the next, across the shown cuts; subsequent short source turns follow in order. Every turn_ref/part range resolves the exact source text and owner from required_dialogue; no EXAMPLE_ONLY text is audible speech. Source speakers alternate only where the actual ledger does. Generous sample windows demonstrate continuation, not a per-turn pacing quota or source-action acceptance. Remaining source turns are absent from this grammar demonstration only: the real answer must include every source turn in order. Never copy this partial example or its timing as the episode answer.')
    assert response_format==frozen
    result={'response_format_sha256':schema_hash,'schema_sha256':_hash(schema),
            'fields':rows,'enum_sets':enum_sets,'example':example,'example_json':example_json,
            'text':'\n'.join(lines)}
    if turn_expansion is not None:result['example_turn_expansion']=turn_expansion
    return result
