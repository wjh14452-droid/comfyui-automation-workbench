"""Deterministic v4.1 identity, reference and six-field projection.

The native parent request authorizes this contract. This module maps IDs and
copies selected data; it never plans a shot, repairs a reference or grants PASS.
"""
from copy import deepcopy
import hashlib
import html
import json
import math
import re

KEY='storyboard_v4_contract'
POLICY='FOUR_FIELDS_TEXT_ROSTER_V1'
STATE='_storyboard_v4'
RENDER_POLICY='NATIVE_V4_SIX_FIELDS_RENDER_V1'
R41_REVISION='R41_FIELD_ROLES_DETERMINISTIC_APPEARANCE_V1'
R41_RENDER_POLICY='NATIVE_R41_SOURCE_BOUNDARY_RENDER_V1'
R42_REVISION='R42_SINGLE_REFERENCE_FACTS_V1'
R42_RENDER_POLICY='NATIVE_R42_SINGLE_REFERENCE_RENDER_V1'
R43_REVISION='R43_PURPOSEFUL_MULTI_SHOT_V1'
R43_RENDER_POLICY='NATIVE_R43_PLANNED_CUT_RENDER_V1'
R44_REVISION='R44_NATURAL_DIALOGUE_PACING_V1'
R44_RENDER_POLICY='NATIVE_R44_NATURAL_PACING_RENDER_V1'
R45_REVISION='R45_CLEAR_SOURCE_RENDER_BINDING_V1'
R45_RENDER_POLICY='NATIVE_R45_SHOT_REFERENCE_RENDER_V1'
R46_REVISION='R46_LEGAL_VISUAL_BINDING_V1'
R46_RENDER_POLICY='NATIVE_R46_LEGAL_BINDING_RENDER_V1'
R47_REVISION='R47_ORDERED_TURN_REFERENCE_V1'
R47_RENDER_POLICY='NATIVE_R47_ORDERED_TURN_RENDER_V1'
API_FIELDS=('summary','retention_analysis','overall_soundscape','non_diegetic_music')
_MODEL_ORDINAL=re.compile(r'<\s*/?\s*(?:Picture|Subject)\s*\d+\s*>',re.I)
_EXECUTION_TAG=re.compile(r'<\s*/?\s*d(?=\s|>)[^>]*>',re.I)


def _require_model_text(segment):
    """Model prose cannot declare caller image ordinals or executable speech.

    Structured dialogue is intentionally outside this walk. Its exact source
    text, including literal tag syntax, remains escaped by render_line.
    """
    def visit(value,path):
        if isinstance(value,str):
            if _MODEL_ORDINAL.search(value):raise ValueError('Model image ordinal forbidden in '+path)
            if _EXECUTION_TAG.search(value):raise ValueError('Execution speech tag forbidden in non-dialogue '+path)
        elif isinstance(value,list):
            for i,row in enumerate(value):visit(row,path+'['+str(i)+']')
        elif isinstance(value,dict):
            for key,row in value.items():
                if key!='dialogue':visit(row,path+'.'+key)
    fields=segment.get('video_prompt_fields') or {}
    for key in API_FIELDS:visit(fields.get(key),'video_prompt_fields.'+key)
    visit(segment.get('shots'),'shots')
    meta=metadata(segment)
    visit(meta.get('raw_end_state'),'end_state')
    for i,row in enumerate(meta.get('text_only_people') or []):
        visit(row.get('text_description'),'text_only_people['+str(i)+'].text_description')


def _require_compiled_ordinals(fields,resolved,segment):
    """Only resolved caller references can introduce final image ordinals."""
    if fields['subject_definitions']!=_subjects(segment,resolved):raise ValueError('Compiled Subject/Picture mapping differs from actual ordered references')
    for value in fields.values():
        # Source dialogue literals have already been escaped; exclude their
        # audible container so final reference checking never edits speech.
        prose=re.sub(r'<d>.*?</d>','',value,flags=re.S)
        for match in _MODEL_ORDINAL.finditer(prose):
            ordinal=re.search(r'\d+',match[0])
            if ordinal is None or not 1<=int(ordinal[0])<=len(resolved):raise ValueError('Compiled image ordinal outside actual ordered references')

def sha(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()

def marker(value):
    if KEY in value and value[KEY]!=POLICY:raise ValueError('Unsupported native v4 storyboard contract')
    return value.get(KEY)==POLICY

def _state(segment):
    state=segment.get('end_state') or {}
    return json.loads(state) if isinstance(state,str) else state

def metadata(segment):
    value=_state(segment).get(STATE)
    if not isinstance(value,dict) or value.get('contract')!=POLICY:
        raise ValueError('Native v4 normalization metadata required')
    return value

def _assets(context):
    return {a['asset_id']:a for a in context.get('global_asset_registry',[]) if isinstance(a,dict) and isinstance(a.get('asset_id'),str)}

def _definition(asset):
    value=asset.get('definition') or {}
    if isinstance(value,str):value=json.loads(value)
    return value if isinstance(value,dict) else {}

def _id(row,*names):
    return next((row[name] for name in names if row.get(name) is not None),None)

def _master(segment):
    meta=metadata(segment);rows=meta.get('text_only_people')
    if not isinstance(rows,list):raise ValueError('Native v4 unique text master required')
    result={};identities=set()
    for row in rows:
        if not isinstance(row,dict):raise ValueError('Native v4 text master row must be an object')
        ref=row.get('text_ref');cid=_id(row,'character_id','person_ref');look=_id(row,'look_id','look_ref')
        name=row.get('name');description=row.get('text_description')
        if any(not isinstance(v,str) or not v.strip() for v in (ref,cid,look,name,description)):
            raise ValueError('Text master requires exact ref, source identity, owned LOOK and one description')
        identity=(_id(row,'person_ref','character_id'),look)
        if ref in result or identity in identities:raise ValueError('Text master repeats a person/LOOK or text_ref')
        result[ref]={**deepcopy(row),'character_id':cid,'look_id':look,'name':name,'text_description':description}
        identities.add(identity)
    return result

def selected_text(segment):
    meta=metadata(segment);refs=meta.get('text_only_person_refs')
    if (not isinstance(refs,list) or any(not isinstance(ref,str) for ref in refs)
            or len(refs)!=len(set(refs))):raise ValueError('Unique native text_ref selections required')
    if 'text_only_person_refs' in segment and segment['text_only_person_refs']!=refs:
        raise ValueError('Segment text_ref selection differs from its native normalization')
    master=_master(segment)
    if any(ref not in master for ref in refs):raise ValueError('Selected text_ref missing from the unique native master')
    return [(ref,master[ref]) for ref in refs]

def _people(segment):
    for si,shot in enumerate(segment.get('shots') or []):
        for pi,person in enumerate(shot.get('visible_characters') or []):
            if isinstance(person,dict):yield si,pi,person

def _person_ids(person):
    return _id(person,'character_id','person_ref'),_id(person,'look_id','look_ref')

def _text_mode(person):
    return person.get('reference_mode',person.get('image_reference_mode','image'))=='text_only'

def overflow_issues(segment,context):
    """Check real overflow/identity only; no description-to-prose mirroring."""
    errors=[]
    def add(path,message):errors.append({'code':'REFERENCE_OVERFLOW_PLAN','path':path,'message':message})
    try:selected=selected_text(segment);master=_master(segment)
    except (ValueError,TypeError,KeyError) as exc:
        add('end_state.'+STATE,str(exc));return errors
    assets=_assets(context);people=list(_people(segment));omitted=set();selected_refs={ref for ref,_ in selected}
    for ref,row in selected:
        cid,look=row['character_id'],row['look_id'];character=assets.get(cid,{});outfit=assets.get(look,{})
        if (character.get('asset_type')!='CHARACTER' or outfit.get('asset_type')!='LOOK'
                or outfit.get('parent_asset_id')!=cid or character.get('definition_status','LOCKED')!='LOCKED'
                or outfit.get('definition_status','LOCKED')!='LOCKED'):
            add('text_only_person_refs','Text reference must identify its locked person and owned LOOK');continue
        if _definition(character).get('role_tier',character.get('role_tier'))=='LEAD':
            add('text_only_person_refs','A protected protagonist image cannot be omitted as a secondary text reference')
        found=[(si,p) for si,_,p in people if p.get('text_ref')==ref]
        if not found:add('text_only_person_refs','Selected text reference must actually remain visible')
        for si,person in found:
            if not _text_mode(person) or _person_ids(person)!=(cid,look):
                add(f'shots[{si}].visible_characters','Text reference belongs to a different selected person or LOOK')
        omitted.add(look)
    for si,pi,person in people:
        if _text_mode(person) and person.get('text_ref') not in selected_refs:
            add(f'shots[{si}].visible_characters[{pi}]','Visible text-only person requires its selected master reference')
    union={aid for shot in segment.get('shots') or [] for aid in shot.get('visible_asset_ids') or []}
    if omitted & (union|set(segment.get('asset_bindings') or [])):
        add('asset_bindings','A text-only LOOK cannot also be uploaded as an image')
    limit=context.get('image_reference_limit',6)
    if type(limit) is not int or limit<1:limit=6
    if selected and len(union|omitted)<=limit:
        add('text_only_person_refs','Text substitution requires a real unique image union above the actual interface limit')
    return errors

def reference_issues(segment,context,end):
    """Actual person/LOOK/group/scene correspondence, with the four exceptions."""
    errors=[]
    def add(code,path,message,**extra):errors.append({'code':code,'path':path,'message':message,**extra})
    assets=_assets(context);bindings=segment.get('asset_bindings') or [];selected=dict(selected_text(segment))
    union=set()
    from storyboard_v4_wire import build_snapshot,revision_for
    snapshot=build_snapshot(context);scenes=snapshot['scenes'];r46_bindings=None
    if revision_for(context)in(R46_REVISION,R47_REVISION):
        from storyboard_v46_binding_directory import build as binding_directory
        r46_bindings=binding_directory(snapshot['people'],context['global_asset_registry'],context['episode_id'])['by_ref']
    from storyboard_group_visual_refs import directory,member_for_name
    groups=directory(list(assets.values()))
    try:
        from storyboard_scene_location_bindings import source_scene_reference_context
        source_rows=source_scene_reference_context(context,end).get('source_scene_references',[])
    except (ValueError,KeyError,TypeError):source_rows=[]
    by_paragraph={row['paragraph_id']:row for row in source_rows}
    try:
        from storyboard_scene_transition import derive
        transitions=derive(context,end)
    except (ValueError,KeyError,TypeError):transitions=[]
    for si,shot in enumerate(segment.get('shots') or []):
        path=f'shots[{si}]';visible=shot.get('visible_asset_ids') or [];union.update(visible)
        for aid in visible:
            if aid not in assets or aid not in bindings:
                add('REFERENCE_IMAGE_MISSING_OR_WRONG',path+'.visible_asset_ids','Visible image must exist and be selected in this actual ordered reference list',asset_id=aid)
        owner_ids=set();declared=set();people=shot.get('visible_characters') or []
        for pi,person in enumerate(people):
            cid,look=_person_ids(person);character=assets.get(cid,{});outfit=assets.get(look,{})
            pp=path+f'.visible_characters[{pi}]'
            if (character.get('asset_type')!='CHARACTER' or look is not None and
                    (outfit.get('asset_type')!='LOOK' or outfit.get('parent_asset_id')!=cid)):
                add('PERSON_REFERENCE_OWNER',pp,'Selected person and LOOK must retain the actual locked parent');continue
            member=member_for_name(groups,person.get('name'))
            from storyboard_actor_binding import _names
            if person.get('name') not in _names(character) and not (member and member[0]['character_id']==cid):
                add('PERSON_REFERENCE_OWNER',pp,'Compatibility source name must map to the actual selected person/group member')
            chosen=look or cid
            if _text_mode(person):
                item=selected.get(person.get('text_ref'))
                if item is None or (item['character_id'],item['look_id'])!=(cid,look):
                    add('PERSON_REFERENCE_OWNER',pp,'Visible text_ref must point to this same locked person and LOOK')
            elif chosen not in visible:
                add('REFERENCE_IMAGE_MISSING_OR_WRONG',pp,'Visible person image is missing from the shot',asset_id=chosen)
            owner_ids.add(cid);declared.add(chosen)
            usage=_definition(outfit).get('usage_rules') or {}
            allowed=usage.get('episode_ids') if isinstance(usage,dict) else None
            if r46_bindings is not None:
                binding=r46_bindings.get(person.get('binding_ref'),{})
                if not binding.get('eligible') or (binding.get('character_id'),binding.get('look_ref'))!=(cid,look):
                    add('REFERENCE_LOOK_STAGE',pp,'Selected binding is not this eligible person/LOOK in the current frozen directory',asset_id=chosen)
            elif isinstance(allowed,list) and allowed and context.get('episode_id') not in allowed:
                add('REFERENCE_LOOK_STAGE',pp,'Selected LOOK belongs to another explicitly locked episode scope',asset_id=chosen)
        for aid in visible:
            a=assets.get(aid,{})
            if a.get('asset_type') in ('CHARACTER','LOOK') and aid not in declared:
                add('REFERENCE_IMAGE_MISSING_OR_WRONG',path+'.visible_characters','Every visible person/group image needs its actual identity entry',asset_id=aid)
        for di,line in enumerate(shot.get('dialogue') or []):
            aid=line.get('speaker_asset_id');a=assets.get(aid,{})
            owner=a.get('parent_asset_id') if a.get('asset_type')=='LOOK' else aid
            if line.get('voice_mode')=='spoken' and owner not in owner_ids:
                add('REFERENCE_IMAGE_MISSING_OR_WRONG',path+f'.dialogue[{di}]','Visible spoken owner requires its person/image or real overflow text reference')
        scene=shot.get('scene_ref');a=assets.get(scene,{})
        if scene not in scenes:add('REFERENCE_SCENE_ID',path+'.scene_ref','Logical scene must select its real caller scene identity')
        expected=set()
        for pid in shot.get('source_paragraph_ids') or []:expected.update(by_paragraph.get(pid,{}).get('location_asset_ids') or [])
        source_scenes={by_paragraph.get(pid,{}).get('scene_instance_key') for pid in shot.get('source_paragraph_ids') or []}
        for transition in transitions:
            if transition.get('scene_instance_key') in source_scenes:expected.update(transition.get('allowed_existing_location_asset_ids') or [])
        if a.get('asset_type')=='LOCATION' and expected and scene not in expected:
            add('REFERENCE_SCENE_ID',path+'.scene_ref','Selected location conflicts with original scene/movement reference facts',expected_location_asset_ids=sorted(expected))
        close=(shot.get('shot_scale')=='close_up' and shot.get('scene_image_required') is False and bool(people))
        if not close and shot.get('scene_image_required') is not True:
            add('REFERENCE_SCENE_IMAGE_MISSING',path+'.scene_image_required','Only a pure person close_up can omit the logical scene image')
        if not close and a.get('asset_type')!='LOCATION':
            add('REFERENCE_SCENE_IMAGE_MISSING',path+'.scene_ref','Non-close-up requires an applicable locked LOCATION image; caller does not invent one')
        if a.get('asset_type')=='LOCATION' and not close and scene not in visible:
            add('REFERENCE_SCENE_IMAGE_MISSING',path+'.visible_asset_ids','Applicable LOCATION image is required for this shot',asset_id=scene)
        actual_locations={aid for aid in visible if assets.get(aid,{}).get('asset_type')=='LOCATION'}
        if a.get('asset_type')=='LOCATION' and actual_locations and actual_locations!={scene}:
            add('REFERENCE_SCENE_ID',path+'.visible_asset_ids','Actual location image must match the chosen logical scene')
        if re.search(r'<(?:Picture|Subject)\s*\d+\s*>',shot.get('video_direction',''),re.I):
            add('REFERENCE_MODEL_ORDINAL',path+'.video_direction','Only the caller maps actual uploaded Picture/Subject ordinals')
    if set(bindings)!=union:add('REFERENCE_IMAGE_MISSING_OR_WRONG','asset_bindings','Actual image bindings must equal the selected shot image union')
    errors.extend(overflow_issues(segment,context))
    return errors

def _time(value):
    if type(value) not in (int,float) or not math.isfinite(value):raise ValueError('Finite API execution time required')
    return format(value,'.15g')

def _voice_identity_notes(segment):
    """Stable source owners, with per-target-video S IDs; never audio uploads."""
    from storyboard_v41_render_boundaries import KEY as facts_key
    from h3_speech_render_policy import roster
    master=metadata(segment)[facts_key]['voice_master'];notes=[]
    for entry in roster(segment):
        matches=[row for row in master if row['character_id']==entry['character_id']
                 and row['source_name'] in entry['names']]
        if len(matches)!=1:raise ValueError('R41 target speaker lacks one frozen source voice identity')
        row=matches[0];name=html.escape(row['source_name'],quote=False)
        note=f"Source speaker {name} is (S{entry['number']}) in this target video. Keep this source speaker's voice identity consistent; preserve the supplied delivery and voice mode."
        descriptions=row['source_voice_descriptions']
        # No translation/inferred age/sex/accent. Non-English locked metadata
        # remains in the frozen master without becoming invented English prose.
        english=[value for value in descriptions.values() if value.isascii()]
        if english:note+=' Locked voice description: '+'; '.join(html.escape(value,quote=False) for value in english)
        notes.append(note)
    return notes

def _subjects(segment,resolved=None):
    meta=metadata(segment);assets={row['asset_id']:row for row in meta['render_assets']}
    ids=segment['asset_bindings'];order=[row['asset_id'] for row in resolved] if resolved is not None else ids
    if len(set(order))!=len(order) or set(order)!=set(ids):raise ValueError('Actual resolved image list must match the selected native references')
    parts=[]
    for index,aid in enumerate(order,1):
        asset=assets.get(aid)
        if not isinstance(asset,dict):raise ValueError('Caller locked reference metadata missing')
        name=html.escape(asset.get('name') or aid,quote=False);kind=asset['asset_type']
        identity=f"{kind} {name}"
        if kind=='LOOK':identity+='; locked dressed appearance of '+html.escape(asset.get('parent_name') or asset['parent_asset_id'],quote=False)
        if resolved is None:parts.append(f'{aid}: {identity}. Image reference not yet assigned an uploaded Picture/Subject ordinal.')
        else:parts.append(f'<Subject {index}> is {identity}, from <Picture {index}> ({aid}). Preserve the selected locked reference identity and design.')
        if kind=='LOOK' and meta.get('rules_revision')in(R45_REVISION,R46_REVISION,R47_REVISION):
            parts.append('Use this selected image as the single base appearance; the supplied shot direction retains its temporary conditions and actions. Do not copy the reference pose or background.')
    for ref,row in selected_text(segment):
        parts.append('Text-only '+ref+' is '+html.escape(row['name'],quote=False)+': '+row['text_description']+' No uploaded image is assigned to this text reference.')
    return '\n'.join(parts) or 'No uploaded visual reference; retain the declared original off-screen voice ownership.'

def _require_r47_turn_projection(segment,context=None):
    """Verify ordered source-turn lookup facts without altering returned order."""
    from storyboard_v47_turns import PROJECTION_POLICY
    meta=metadata(segment);proof=meta.get('turn_projection') or {}
    if proof.get('policy')!=PROJECTION_POLICY or proof.get('native_raw_sha256')!=meta.get('raw_sha256'):
        raise ValueError('R47 native turn projection differs from its original raw response')
    for key in ('native_raw_sha256','expanded_input_sha256','ledger_sha256','projection_sha256'):
        if not isinstance(proof.get(key),str) or re.fullmatch('[0-9a-f]{64}',proof[key]) is None:
            raise ValueError('R47 complete native/expanded/ledger hash domains required')
    part=proof.get('segment_turns') or {}
    if part.get('segment_index')!=meta.get('segment_index') or len(part.get('shots',[]))!=len(segment['shots']):
        raise ValueError('R47 source-turn projection lacks this exact segment')
    ledger=None
    if context is not None:
        from storyboard_v4_wire import build_snapshot
        ledger=build_snapshot(context)['turn_ledger']
        if ledger['ledger_sha256']!=proof['ledger_sha256']:
            raise ValueError('R47 source-turn ledger differs from the frozen caller source')
    raw_keys=('source_paragraph_id','speaker_ref','voice_mode','text','start','end')
    for si,(shot,fact)in enumerate(zip(segment['shots'],part['shots'])):
        actual=[]
        for li,line in enumerate(shot.get('dialogue',[])):
            row={key:line.get(key) for key in ('turn_ref','part_start','part_end','delivery')}
            row.update(line_index=li,expanded_line_sha256=sha({key:line[key] for key in raw_keys}))
            actual.append(row)
            if ledger is not None:
                turn=ledger['by_ref'].get(row['turn_ref']);lo,hi=row['part_start'],row['part_end']
                if (turn is None or type(lo)is not int or type(hi)is not int or not 0<=lo<hi<=turn['char_length']
                        or row['delivery']not in turn['allowed_delivery']
                        or line['text']!=turn['text'][lo:hi]
                        or line['source_paragraph_id']!=turn['source_paragraph_id']
                        or line['speaker_ref']!=turn['speaker_ref']
                        or line['voice_mode']!=('off_screen'if row['delivery']=='off_screen'else turn['voice_mode'])):
                    raise ValueError('R47 rendered speech differs from its immutable source turn part')
        if fact.get('shot_index')!=si or fact.get('lines')!=actual:
            raise ValueError('R47 rendered speech order or source-turn facts changed')
    return proof['expanded_input_sha256']


def _require_r46_projection(segment,context=None):
    """Keep native raw, expanded pair raw and reference-map hashes distinct."""
    from storyboard_v46_wire_projection import POLICY as projection_policy
    meta=metadata(segment);proof=meta.get('binding_projection') or {};mapping=meta.get('reference_mapping') or {}
    expected_native=_require_r47_turn_projection(segment,context) if meta.get('rules_revision')==R47_REVISION else meta.get('raw_sha256')
    if (proof.get('policy')!=projection_policy or proof.get('native_raw_sha256')!=expected_native
            or mapping.get('input_sha256')!=proof.get('expanded_input_sha256')
            or mapping.get('mapping_sha256')!=proof.get('legacy_reference_mapping_sha256')):
        raise ValueError('R46 native/expanded/reference-map hash domains differ from their bound projection')
    for key in ('native_raw_sha256','directory_sha256','expanded_input_sha256','legacy_reference_mapping_sha256','projection_sha256'):
        if not isinstance(proof.get(key),str) or re.fullmatch('[0-9a-f]{64}',proof[key]) is None:
            raise ValueError('R46 complete projection hash domains required')
    segment_proof=proof.get('segment_bindings') or {}
    if segment_proof.get('segment_index')!=meta.get('segment_index') or len(segment_proof.get('shots',[]))!=len(segment['shots']):
        raise ValueError('R46 exact segment visual binding projection required')
    directory=None
    if context is not None:
        from storyboard_v4_wire import build_snapshot
        directory=build_snapshot(context)['binding_directory']
        if directory['directory_sha256']!=proof['directory_sha256']:
            raise ValueError('R46 projection directory differs from the frozen caller directory')
    for si,(shot,fact) in enumerate(zip(segment['shots'],segment_proof['shots'])):
        actual=[{'binding_ref':p.get('binding_ref'),'person_ref':p.get('person_ref'),'character_id':p.get('character_id'),'look_ref':p.get('look_id')} for p in shot.get('visible_characters',[])]
        if fact.get('shot_index')!=si or fact.get('bindings')!=actual:
            raise ValueError('R46 shot binding identities differ from the native lookup projection')
        if directory is not None:
            for row in actual:
                binding=directory['by_ref'].get(row['binding_ref'],{})
                if not binding.get('eligible') or any(binding.get(key)!=row[key] for key in ('person_ref','character_id','look_ref')):
                    raise ValueError('R46 shot binding is not its exact eligible caller pair')


def _require_r46_compiled_bindings(fields):
    """Only reserved visual binding tokens must resolve; audible text is exact."""
    token=re.compile(r'(?<![A-Za-z0-9_])BIND_[0-9a-f]{24}(?![A-Za-z0-9_])',re.I)
    for value in fields.values():
        prose=re.sub(r'<d>.*?</d>','',value,flags=re.S)
        if token.search(prose):raise ValueError('Unresolved R46 visual binding in final compiled execution fields')


def _require_r47_compiled_turns(fields):
    """Source-turn control refs are not execution prose or audible additions."""
    token=re.compile(r'(?<![A-Za-z0-9_])TURN_[0-9a-f]{24}(?![A-Za-z0-9_])',re.I)
    for value in fields.values():
        prose=re.sub(r'<d>.*?</d>','',value,flags=re.S)
        if token.search(prose):raise ValueError('Unresolved R47 source-turn control reference in final compiled execution fields')


def _render_binding(segment):
    meta=metadata(segment)
    from h3_speech_render_policy import ROSTER
    value={'contract':POLICY,'raw_sha256':meta.get('raw_sha256'),'snapshot_sha256':meta.get('snapshot_sha256'),
        'segment_index':meta.get('segment_index'),'api_fields':{key:segment['video_prompt_fields'][key] for key in API_FIELDS},
        'shots':segment['shots'],'asset_bindings':segment['asset_bindings'],'text_master':meta.get('text_only_people'),
        'text_refs':meta.get('text_only_person_refs'),'raw_end_state':meta.get('raw_end_state'),
        'render_assets':meta.get('render_assets'),'speech_roster':_state(segment).get(ROSTER)}
    if meta.get('render_contract')in(R41_RENDER_POLICY,R42_RENDER_POLICY,R43_RENDER_POLICY,R44_RENDER_POLICY,R45_RENDER_POLICY,R46_RENDER_POLICY,R47_RENDER_POLICY):
        from storyboard_v41_render_boundaries import KEY as facts_key
        value.update(rules_revision=meta.get('rules_revision'),render_skill=meta.get('render_skill'),
                     source_speech_render_facts=meta.get(facts_key))
    if meta.get('render_contract')in(R46_RENDER_POLICY,R47_RENDER_POLICY):value['binding_projection']=deepcopy(meta.get('binding_projection'))
    if meta.get('render_contract')==R47_RENDER_POLICY:value['turn_projection']=deepcopy(meta.get('turn_projection'))
    return sha(value)

def compile_enabled(segment):
    value=_state(segment).get(STATE)
    if value is None:return False
    meta=metadata(segment)
    if meta.get('render_contract')in(R46_RENDER_POLICY,R47_RENDER_POLICY):_require_r46_projection(segment)
    if (meta.get('render_contract') not in (RENDER_POLICY,R41_RENDER_POLICY,R42_RENDER_POLICY,R43_RENDER_POLICY,R44_RENDER_POLICY,R45_RENDER_POLICY,R46_RENDER_POLICY,R47_RENDER_POLICY) or not isinstance(meta.get('render_assets'),list)
            or type(meta.get('segment_index')) is not int or meta['segment_index']<0
            or any(not isinstance(meta.get(key),str) or re.fullmatch('[0-9a-f]{64}',meta[key]) is None for key in ('raw_sha256','snapshot_sha256'))
            or meta.get('render_binding')!=_render_binding(segment)):
        raise ValueError('Native v4 deterministic render metadata/binding missing or changed')
    if meta.get('render_contract')in(R41_RENDER_POLICY,R42_RENDER_POLICY,R43_RENDER_POLICY,R44_RENDER_POLICY,R45_RENDER_POLICY,R46_RENDER_POLICY,R47_RENDER_POLICY):
        from storyboard_v41_render_boundaries import KEY as facts_key
        expected_revision=R47_REVISION if meta.get('render_contract')==R47_RENDER_POLICY else R46_REVISION if meta.get('render_contract')==R46_RENDER_POLICY else R45_REVISION if meta.get('render_contract')==R45_RENDER_POLICY else R44_REVISION if meta.get('render_contract')==R44_RENDER_POLICY else R43_REVISION if meta.get('render_contract')==R43_RENDER_POLICY else R42_REVISION if meta.get('render_contract')==R42_RENDER_POLICY else R41_REVISION
        if (meta.get('rules_revision')!=expected_revision or not isinstance(meta.get(facts_key),dict)
                or meta[facts_key].get('rules_revision')!=R41_REVISION
                or not isinstance(meta.get('render_skill'),dict)):
            raise ValueError('R41 render is missing its bound source facts and exact Skill identity')
        from storyboard_v4_wire import _skill_spec
        skill=meta['render_skill'];expected=_skill_spec(skill.get('revision_id'),expected_revision,skill.get('prompt_revision'))
        expected_keys={'skill_id','revision_id','content_sha256'}
        if 'prompt_revision' in json.loads(expected['skill_content']):expected_keys.add('prompt_revision')
        if (set(skill)!=expected_keys
                or skill['skill_id']!=expected['skill_id']
                or skill['content_sha256']!=sha(expected['skill_content'])
                or meta[facts_key].get('facts_sha256')!=sha({k:v for k,v in meta[facts_key].items() if k!='facts_sha256'})):
            raise ValueError('R41 derived render Skill or source facts differ from the exact frozen contract')
    return True

