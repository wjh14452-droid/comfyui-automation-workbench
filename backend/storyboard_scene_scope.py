"""Source-scoped visual permits for native storyboard shots and the provider wire."""
import copy
from .presence import presence_type

KEY='storyboard_scene_scope_wire'
CONTRACT='R52_LOCKED_SCENE_SHOT_REFERENCES_V1'

def enabled(request):
    return request.get(KEY)==CONTRACT


def text_only_props(request):
    """Only a fully locked director request can prove no prop ID is available."""
    from .director_brief import MARKER
    payload = request.get('payload') or {}
    return (enabled(request) and request.get('director_instruction') == MARKER
            and request.get('storyboard_inline_cuts') and not request.get('patch_contract')
            and payload.get('task_mode') == 'PLAN_EPISODE' and locked(payload)
            and not any(s['prop_refs'] for s in scenes(payload))
            and isinstance(payload.get('asset_roster'), list)
            and not any(a.get('asset_type') == 'PROP' for a in payload['asset_roster']))

def scenes(payload):
    return ((payload.get('formal_scene_relationships') or {}).get('episode') or {}).get('scenes') or []

def locked(payload):
    rows=scenes(payload)
    return bool(rows and set(payload.get('locked_scene_cast_ids') or ())=={s['scene_id'] for s in rows}
        and not ((payload.get('formal_scene_relationships') or {}).get('episode') or {}).get('unresolved')
        and not any((payload.get('input_unresolved_hints') or {}).values())
        and all(isinstance(s.get('prop_refs'),list) and s.get('location_refs') for s in rows))

def _time_map(payload):
    from .scene_reference_integrity import _time_by_paragraph
    return _time_by_paragraph(payload.get('issued_scene_evidence') or {},payload.get('source_units') or [])

def same_continuity(rows, all_rows, loc, timings):
    """Same contiguous physical location/time, not merely same episode/LOC name."""
    if not rows or not loc:return False
    indices=[all_rows.index(x) for x in rows]
    if indices!=list(range(indices[0],indices[0]+len(indices))):return False
    if any(s.get('location_refs')!=[loc] or s.get('return_to') for s in rows):return False
    layers={s.get('time_layer') for s in rows}
    if layers != {'PRESENT'}:return False
    times=[{timings[p] for p in s.get('source_paragraph_ids',[]) if p in timings} for s in rows]
    return all(len(t)==1 and t==times[0] for t in times) and bool(times[0])

def matched_scenes(shot,payload):
    """Resolve all source-owned rows, safely allowing shared continuous headings."""
    rows=scenes(payload);loc=shot.get('scene_ref')
    units={u.get('paragraph_id'):u for u in payload.get('source_units',[])}
    issued=set(shot.get('source_paragraph_ids') or [])
    anchors={a for a in issued
             if not (units.get(a,{}).get('analysis_only') or units.get(a,{}).get('kind') in ('episode','blank'))}
    # Historical/native establishment shots may only cite a structural row
    # that the frozen scene explicitly owns. It supplies scope, not action
    # evidence, and never permits an unassigned LOCATION fallback.
    if not anchors:anchors=issued
    if not anchors:return []
    if any(sum(a in (s.get('source_paragraph_ids') or []) for s in rows)!=1 for a in anchors):return []
    chosen=[s for s in rows if anchors.intersection(s.get('source_paragraph_ids') or [])]
    if len(chosen)==1:return chosen if loc in (chosen[0].get('location_refs') or []) else []
    return chosen if same_continuity(chosen,rows,loc,_time_map(payload)) else []

def _scene_bindings(scene,loc,directory,payload):
    hidden={p.get('person_ref') for s in payload.get('nonvisual_scene_people',[]) if s.get('scene_id')==scene['scene_id']
            for p in s.get('people',[]) if presence_type(p) in ('mentioned','offscreen')}
    out=set()
    for p in scene.get('people') or []:
        if presence_type(p)!='visible' or p.get('person_ref') in hidden:continue
        if p.get('location_refs') and loc not in p['location_refs']:continue
        looks=set(p.get('look_refs') or [])
        explicit=set(p.get('binding_refs') or [])
        for ref,b in directory.items():
            if p.get('person_ref') not in (b.get('person_ref'),b.get('character_id')):continue
            if b.get('look_ref') not in looks:continue
            if explicit and ref not in explicit:continue
            out.add(ref)
    return out

def scopes(request):
    payload=request.get('payload') or {};full=(request.get('original_request') or {}).get('payload') or payload
    if not enabled(request) or not locked(payload):return []
    rows=scenes(payload);directory={b['binding_ref']:b for b in payload.get('visual_binding_directory',[]) if b.get('eligible',True)}
    source_ids={u.get('paragraph_id') for u in payload.get('source_units',[])}
    props={a.get('asset_id') for a in payload.get('asset_roster',[]) if a.get('asset_type')=='PROP'}
    times=_time_map(full)
    from .scene_reference_integrity import recorded_locations
    recorded=recorded_locations(full,(full.get('issued_scene_evidence') or {}).get('locations') or {})
    result=[]
    from .scene_continuity import boundaries
    windows=boundaries(payload)
    from .shot_form_contract import transitions, cast_permits
    edges=transitions(payload)
    def add(chosen,loc):
        ids=set().union(*(set(s.get('source_paragraph_ids') or []) for s in chosen))&source_ids
        if not ids:return
        if recorded and len(chosen)==1 and loc in recorded.values():
            # Restrict a playback-only location to its own issued paragraphs.
            # A real location with additional physical action stays available.
            evidence={pid for row in chosen[0].get('location_evidence') or () if row.get('location_ref')==loc
                      for pid in row.get('source_evidence_ids') or ()}
            if evidence and all(recorded.get(pid)==loc for pid in evidence):
                ids.intersection_update(evidence)
                if not ids:return
        cast=set.intersection(*(_scene_bindings(s,loc,directory,payload) for s in chosen))
        allowed_props=set.intersection(*(set(s.get('prop_refs') or []) for s in chosen))&props
        key='+'.join(s['scene_id'] for s in chosen)+'/'+loc
        row={'scope_ref':key,'scene_ids':[s['scene_id'] for s in chosen],'location_ref':loc,
             'source_paragraph_ids':sorted(ids),'binding_refs':sorted(cast),'prop_refs':sorted(allowed_props)}
        if windows:
            active={}
            permitted_changes=[]
            if edges:
                permitted_changes=cast_permits(edges,row['scene_ids'],ids,{directory[x].get('person_ref') for x in cast})
                if permitted_changes:row['form_transitions']=permitted_changes
            for ref in sorted(cast):
                b=directory[ref]
                permitted=set(ids)
                for scene in chosen:
                    window=windows.get((scene['scene_id'],b.get('person_ref')))
                    if window:
                        permitted.difference_update(i for i in ids if i in window and window[i]!=b.get('look_ref'))
                # A continuous change is the only exception to the ordinary one-form window.
                permitted.update(item['paragraph_id'] for item in permitted_changes if item['from_ref']==b.get('person_ref'))
                if permitted!=ids:active[ref]=sorted(permitted)
            if active:row['look_paragraphs']=active
        result.append(row)
    for i,s in enumerate(rows):
        for loc in s['location_refs']:add([s],loc)
        # Include contiguous shared-scope options only for positively proven
        # same-place, same-time headings with common frozen references.
        if len(s['location_refs'])==1:
            loc=s['location_refs'][0]
            for end in range(i+2,len(rows)+1):
                chosen=rows[i:end]
                if not same_continuity(chosen,rows,loc,times):break
                add(chosen,loc)
    return result

def choose_scope(shot,rows):
    loc=shot.get('scene_ref');anchors=set(shot.get('source_paragraph_ids') or [])
    options=[r for r in rows if loc==r['location_ref'] and anchors and anchors<=set(r['source_paragraph_ids'])]
    return min(options,key=lambda r:len(r['scene_ids'])) if options else None

CAST_SCOPE_RULE = (
    '本场名单是候选范围。本镜只列镜头实际拍到的人，包括可见听者和有剧情依据的群像。'
    '按原稿入场、离场和所在位置选人。画外声音、被提名者和未入镜的受话人不占图片。'
    '同名职务按本场已锁身份处理，写明实际人数。普通群像图只定外观。按原稿写本镜总人数，群中单独绑定的成员计入总数，写清其余人数。'
    '不列未选人物或编号。end_state.person_states只写本段实际出镜人的状态，不能从末态反推加人。'
    '道具状态不授予参考图，prop_refs仍按本镜范围选。'
)


def _restrict_states(array, key, allowed):
    if not array or allowed is None:
        return
    field=array.get('items',{}).get('properties',{}).get(key)
    if not isinstance(field,dict):
        return
    valid=[ref for ref in field.get('enum',sorted(allowed)) if ref in allowed]
    if valid:
        field['enum']=valid
    else:
        field.pop('enum',None)
        array.update(minItems=0,maxItems=0)


def state_people(payload, bindings):
    directory={b['binding_ref']:b.get('person_ref') or b.get('character_id')
               for b in payload.get('visual_binding_directory',()) if b.get('binding_ref')}
    if any(not directory.get(ref) for ref in bindings):
        return None
    return {directory[ref] for ref in bindings}


def project_cast(payload, issued, visible):
    """Project an already locked cast onto the transport copy, never the source ledger.

    A full-series name match can help resolve ambiguous evidence upstream. After
    approval it must not reissue all homonyms as listeners or costume options.
    """
    roster=payload.get('person_roster')
    if visible is None or not isinstance(roster,list) or not locked(payload):
        return None
    actors=set(visible)
    for scene in scenes(payload):
        actors.update(scene.get('voice_refs') or ())
        actors.update(row.get('person_ref') for row in scene.get('people',()))
    for scene in payload.get('nonvisual_scene_people') or ():
        actors.update(row.get('person_ref') for row in scene.get('people',()))
    for key in ('required_dialogue','speaker_roster'):
        for turn in payload.get(key) or ():
            actors.update(turn.get(k) for k in ('person_ref','character_id','speaker_ref','addressee_ref'))
            listener=turn.get('source_listener')
            if isinstance(listener,dict):actors.add(listener.get('person_ref'))
    directory=[b for b in payload.get('visual_binding_directory',()) if b.get('binding_ref') in issued]
    actors.update(b.get('character_id') for b in directory)
    actors.discard(None)
    looks={b.get('look_ref') for b in directory if b.get('look_ref')}
    # A locked empty cast (e.g. a landscape) is meaningful. Only fall back
    # to the old roster for historical requests missing the cast itself.
    if not actors and any(not isinstance(s.get('people'),list) for s in scenes(payload)):
        return None
    if 'fixed_group_visual_references' in payload:
        kept=[g for g in payload['fixed_group_visual_references']
              if g.get('look_id') in looks or g.get('character_id') in visible]
        payload['fixed_group_visual_references']=kept
        for group in kept:
            actors.update(m['character_ref'] for m in group.get('members',()) if m.get('character_ref'))
    selected=[x for x in roster if x.get('person_ref') in actors or x.get('character_id') in actors]
    for row in selected:
        if isinstance(row.get('owned_look_refs'),list):
            row['owned_look_refs']=[ref for ref in row['owned_look_refs'] if ref in looks]
        if isinstance(row.get('eligible_binding_refs'),list):
            row['eligible_binding_refs']=[ref for ref in row['eligible_binding_refs'] if ref in issued]
    payload['person_roster']=selected
    if 'asset_roster' in payload:
        allowed={'CHARACTER':actors,'LOOK':looks}
        payload['asset_roster']=[r for r in payload['asset_roster'] if r.get('asset_type') not in allowed
                                 or r.get('asset_id') in allowed[r['asset_type']]]
    if 'locked_appearance_descriptions' in payload:
        payload['locked_appearance_descriptions']=[row for row in payload['locked_appearance_descriptions']
                 if row.get('binding_ref') in issued or (not row.get('binding_ref') and row.get('look_ref') in looks)]
    return actors


def restrict_state_schema(fields, people, props=None):
    """A state describes continuity. It never grants an extra shot reference."""
    _restrict_states(fields.get('person_states'),'person_ref',people)
    _restrict_states(fields.get('prop_states'),'prop_ref',props)


def apply_schema(node,rows):
    fields=node.get('properties') or {}
    keys=('scene_ref','source_paragraph_ids','visible_characters','prop_refs')
    if not rows or not all(k in fields for k in keys):return
    choices=[]
    allowed_loc=fields['scene_ref'].get('enum')
    for row in rows:
        if allowed_loc and row['location_ref'] not in allowed_loc:continue
        source=copy.deepcopy(fields['source_paragraph_ids'])
        allowed=source.get('items',{}).get('enum')
        ids=[x for x in row['source_paragraph_ids'] if allowed is None or x in allowed]
        if not ids:continue
        source['items']['enum']=ids
        cast=copy.deepcopy(fields['visible_characters'])
        binding=cast.get('items',{}).get('properties',{}).get('binding_ref')
        if binding is None:return
        prior=binding.get('enum');valid=[x for x in row['binding_refs'] if prior is None or x in prior]
        if valid:binding['enum']=valid
        else:binding.pop('enum',None);cast['maxItems']=0;cast['minItems']=0
        prop=copy.deepcopy(fields['prop_refs']);prior=prop.get('items',{}).get('enum')
        valid=[x for x in row['prop_refs'] if prior is None or x in prior]
        if valid:prop['items']['enum']=valid
        else:prop['items'].pop('enum',None);prop['maxItems']=0;prop['minItems']=0
        props={'scope_ref':{'type':'string','enum':[row['scope_ref']]},
               'source_paragraph_ids':source,'visible_characters':cast,'prop_refs':prop}
        choices.append({'type':'object','properties':props,'required':list(props),'additionalProperties':False})
    if not choices:return
    for k in keys:fields.pop(k);node['required'].remove(k)
    fields['shot_references']={'anyOf':choices} if len(choices)>1 else choices[0]
    node['required'].append('shot_references')

def pack_example(shot,rows):
    if not all(k in shot for k in ('scene_ref','source_paragraph_ids','visible_characters','prop_refs')):return
    row=choose_scope(shot,rows)
    refs={k:shot.pop(k) for k in ('source_paragraph_ids','visible_characters','prop_refs')}
    loc=shot.pop('scene_ref')
    if row:
        # The immutable original stays in candidate_before_patch; the model
        # sees only permitted choices, with the original issue separately.
        refs['visible_characters']=[b for b in refs['visible_characters'] if b.get('binding_ref') in row['binding_refs']]
        refs['prop_refs']=[p for p in refs['prop_refs'] if p in row['prop_refs']]
        refs['scope_ref']=row['scope_ref']
    else:refs['scope_ref']='INVALID_OR_CONTEXT_ONLY_DO_NOT_RETURN'
    shot['shot_references']=refs

def expand(shot,rows,*,strict=True):
    if 'shot_references' not in shot:return False
    refs=shot.pop('shot_references')
    if not isinstance(refs,dict) or set(refs)!= {'scope_ref','source_paragraph_ids','visible_characters','prop_refs'}:
        raise ValueError('镜头引用必须使用完整shot_references对象。')
    if any(k in shot for k in ('scene_ref','source_paragraph_ids','visible_characters','prop_refs','scene_prop_refs')):
        raise ValueError('镜头同时返回了旧引用和shot_references。')
    row=next((r for r in rows if r['scope_ref']==refs['scope_ref']),None)
    if not row:
        if strict:raise ValueError('镜头场次引用未发放：'+str(refs['scope_ref']))
        shot.update(scene_ref='INVALID_SCENE_SCOPE',source_paragraph_ids=refs['source_paragraph_ids'],visible_characters=refs['visible_characters'],prop_refs=refs['prop_refs'])
        return True
    if strict and (not set(refs['source_paragraph_ids'])<=set(row['source_paragraph_ids'])
                   or any(b.get('binding_ref') not in row['binding_refs'] for b in refs['visible_characters'])
                   or not set(refs['prop_refs'])<=set(row['prop_refs'])):
        raise ValueError('镜头引用超出已锁定场次范围：'+row['scope_ref'])
    shot.update(scene_ref=row['location_ref'],source_paragraph_ids=refs['source_paragraph_ids'],
                visible_characters=refs['visible_characters'],prop_refs=refs['prop_refs'])
    return True
