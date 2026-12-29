"""Lossless normalization of complete director replies before strict validation."""
import re

_SCALES={'中景':'medium','中近景':'medium_close','近景':'close','特写':'close_up','大特写':'close_up',
         '全景':'wide','中全景':'wide','中广景':'wide','远景':'long'}


def _text_only_closing_state(state, shots):
    """Rebuild an omitted empty list, or preserve complete legacy label/state pairs.

    Never reinterpret IDs, mutate shot references, or salvage partial states.
    """
    if not isinstance(state,dict) or set(state)-{'prop_states'} != {'lighting','person_states'}:
        return None
    if not all(isinstance(s.get('shot_references'),dict) and s['shot_references'].get('prop_refs')==[] for s in shots):
        return None
    if 'prop_states' not in state:
        state['prop_states']=[]
        return 'empty_prop_states'
    notes=state['prop_states']
    if (not isinstance(notes,list) or not notes or not isinstance(shots[-1].get('description'),str)
            or not shots[-1]['description'].strip()):
        return None
    details=[]
    for row in notes:
        if not isinstance(row,dict) or set(row)!={'prop_ref','state'}:
            return None
        label,detail=row['prop_ref'],row['state']
        if (not isinstance(label,str) or not isinstance(detail,str) or not detail.strip()
                or not re.fullmatch(r"[\u4e00-\u9fffA-Za-z][\u4e00-\u9fffA-Za-z· ’'-]{0,47}",label)
                or re.match(r'^(?:PROP|CHR|LOOK|LOC|BIND|PERSON)\b',label,re.I)
                or re.search(r'(?:PROP|BIND|LOOK|LOC)_',detail,re.I)):
            return None
        details.append(label+'：'+detail)
    closing=shots[-1]['description']
    shots[-1]['description']=closing+('' if closing.endswith(('。','.','！','!')) else '。')+'收镜时，'+' '.join(details)
    state['prop_states']=[]
    return 'text_only_prop_states'


def normalize(obj,request):
    if (not request.get('storyboard_inline_cuts') or request.get('patch_contract') or
            not isinstance(obj,dict) or set(obj)!={'episode_id','done','segments','appearance_candidates'}
            or obj['done'] is not True or not isinstance(obj['segments'],list) or not obj['segments']):
        return []
    groups=obj['segments']
    flat=all(isinstance(row,dict) and set(row)=={'duration','opening_frame_mode','first_shot','following_shots','end_state'}
             for row in groups)
    if not flat and not all(isinstance(row,dict) and set(row)=={'segment'} for row in groups):return []
    payload=request['payload']
    from .storyboard_scene_scope import text_only_props
    local_objects = text_only_props(request)
    turns={t['turn_ref']:t for t in payload.get('required_dialogue',[]) if t.get('turn_ref')}
    from .storyboard_speech_choices import menu
    choices=None
    scope_props=None
    audit=[]
    if flat:
        groups=[{'segment':row} for row in groups]
        obj['segments']=groups
        audit.append('segment_envelope')
    for row in groups:
        seg=row['segment']
        if not isinstance(seg,dict) or not isinstance(seg.get('following_shots'),list):continue
        shots=[seg.get('first_shot'),*seg['following_shots']]
        if not all(isinstance(s,dict) for s in shots):continue
        state=seg.get('end_state')
        if isinstance(state,dict) and isinstance(state.get('person_states'),list):
            for person in state['person_states']:
                if (isinstance(person,dict) and set(person)=={'person_ref','position','posture','gaze'}
                        and isinstance(person['posture'],str)):
                    person['pose']=person.pop('posture')
                    audit.append('pose_alias')
        # If a different scene owns all issued props, closing an empty
        # scope is just as deterministic. Do not erase a missing state
        # for any selected, unverified or out-of-scope prop.
        empty_scope=False
        if (not local_objects and isinstance(state,dict) and 'prop_states' not in state
                and all((s.get('shot_references') or {}).get('prop_refs')==[] for s in shots)):
            from .storyboard_scene_scope import scopes
            if scope_props is None:
                scope_props={s['scope_ref']:s.get('prop_refs') for s in scopes(request)}
            empty_scope=bool(scope_props) and all(scope_props.get(s['shot_references'].get('scope_ref'))==[] for s in shots)
        if local_objects or empty_scope:
            restored=_text_only_closing_state(state,shots)
            if restored:
                audit.append(restored)
        if (isinstance(state,dict) and set(state)=={'lighting','people','props'}
                and isinstance(state['people'],list) and isinstance(state['props'],list)
                and all(isinstance(p,dict) and set(p)-{'state'}=={'person_ref','position','posture','gaze'}
                        and isinstance(p['posture'],str)
                        and ('state' not in p or isinstance(p['state'],str) and p['state'].strip())
                        for p in state['people'])
                and all(isinstance(s,str) and s.strip() and not re.search(r'\b(?:PROP_|BIND_|CHR_|PERSON\()',s) for s in state['props'])
                and (not state['props'] or all(isinstance(s.get('shot_references'),dict)
                        and s['shot_references'].get('prop_refs')==[] for s in shots))
                and isinstance(shots[-1].get('description'),str)):
            # Text-only objects are retained as closing action details. They
            # cannot become asset IDs or consume a reference image.
            if state['props']:
                shots[-1]['description']+='。收镜时，'+' '.join(state['props'])
            people=state.pop('people')
            for person in people:
                person['pose']=person.pop('posture')
                if 'state' in person:
                    person['pose']+='。'+person.pop('state')
            state.update(person_states=people,prop_states=[])
            del state['props']
            audit.append('closing_state')
        for shot in shots:
            scale=shot.get('shot_scale')
            if isinstance(scale,str):
                label=scale.removeprefix('双人')
                composed=re.fullmatch(r'(中近景|近景|中景|特写|大特写|全景|中全景|中广景|远景)(?:单人|双人|[两三四五六七八九十多]人)?(?:关系|移动|过肩|固定|跟拍)?镜头',label)
                if composed and isinstance(shot.get('description'),str):
                    # Preserve the original blocking qualifier alongside the
                    # normalized shot scale; ambiguous two-scale labels fail.
                    if scale not in shot['description']:
                        shot['description']=scale+'，'+shot['description']
                    label=composed[1]
                if label in _SCALES:
                    shot['shot_scale']=_SCALES[label]
                    audit.append('shot_scale')
            if not isinstance(shot.get('dialogue'),list):continue
            for line in shot['dialogue']:
                if not isinstance(line,dict) or not isinstance(line.get('speech_ref'),str) or not line.get('speaker_choice'):continue
                if choices is None:choices=menu(request)[0]
                part=choices.get(line['speech_ref'])
                turn=turns.get(part[0]) if part else None
                if (not turn or turn.get('speaker_ref')!=line['speaker_choice']
                    or turn.get('speaker_choices') or turn.get('speaker_options') or turn.get('speaker_candidates')):continue
                if line.get('voice_evidence_ref')==turn['speaker_ref'] and turn.get('source_paragraph_id'):
                    line['voice_evidence_ref']=turn['source_paragraph_id']
                # Never erase a speaker selection required by the wire.
                spec=request.get('response_format',{}).get('json_schema',{}).get('schema',{})
                fields=spec.get('properties',{}).get('segments',{}).get('items',{}).get('properties',{}).get('segment',{}).get('properties',{})
                dialogue=fields.get('shots',{}).get('items',{}).get('properties',{}).get('dialogue',{}).get('items',{})
                if 'properties' in dialogue and 'speaker_choice' not in dialogue['properties']:
                    line.pop('speaker_choice')
                    audit.append('confirmed_speaker')
    return sorted(set(audit))
