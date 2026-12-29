"""API-selected secondary person text descriptions for an actual image overflow.

No image selection, segment splitting, source editing or request is done here.
The exception belongs to a newly frozen native storyboard job only.
"""
from copy import deepcopy
import json
import re

KEY = 'storyboard_reference_overflow_policy'
POLICY = 'API_SECONDARY_TEXT_ONLY_V1'
PLAN = 'reference_overflow_plan'
MODE = 'image_reference_mode'
RULE = '''IMAGE REFERENCE OVERFLOW, SAME RESPONSE: Keep the planned video segment
count, source cursor span, shot order, all people, actions and exact dialogue.
The interface accepts one to six actual images. First count the complete unique
required image union, including the available continuous LOCATION and props.
If it fits six, retain the normal complete visible-person image plan. Only when
it exceeds six, YOU select secondary people to represent with natural text.
Prioritize protagonists and current speakers for images. A secondary speaker
may be text-only when needed; retain the exact registered speaker_asset_id,
source name, voice_mode, dialogue and independent S voice identity. Never turn
spoken speech into off-screen speech to avoid a reference. Never omit a lead,
required scene/location, prop or vehicle reference. Fixed-group shared pictures
remain compact references; retain every member's own source name and voice.
For an overflow return end_state.reference_overflow_plan =
{candidate_asset_ids:[the COMPLETE required unique image union BEFORE omission],
text_only_people:[{character_id:exact registered CHARACTER,look_id:its exact
locked LOOK,name:exact source name,text_description:concrete natural visual
description,reason:why this secondary person was selected}]}. In every shot
where an omitted person is visible retain visible_characters with the same
name/character_id/look_id plus image_reference_mode:'text_only' and the exact
text_description. Keep the locked LOOK and wardrobe continuity as identity
metadata, but exclude its image from visible_asset_ids and asset_bindings.
Write that name and text_description in its video_direction and in the canonical
video prompt so its actions and presence survive. Use natural prose for these
people, never their unbound LOOK/CHARACTER token or a guessed Subject/Picture.
All actually bound images retain ordinary IDs, uploaded order and <=6 cap.
Do not remove assets from the registry, borrow another person's image, erase
dialogue, change source ownership or add segments. If protected non-person/lead
images alone exceed six, report the concrete capacity problem for automatic
repair; do not invent a lossy image subset or silently change the source span.
'''


class ReferenceOverflowRejected(ValueError):
    def __init__(self, diagnostics):
        self.diagnostics=deepcopy(diagnostics)
        super().__init__(diagnostics[0]['message'])


def marker(value):
    if KEY in value and value[KEY] != POLICY:
        raise ValueError('Unsupported frozen image-reference overflow policy')
    return value.get(KEY) == POLICY


def check_job(job, context=None):
    parts = (job.get('payload', {}), job.get('versions', {}))
    if not any(KEY in part for part in parts):
        if context is not None and KEY in context:
            raise ValueError('Old task cannot acquire image-reference overflow policy')
        return False
    if not all(marker(part) for part in parts):
        raise ValueError('Image-reference overflow requires both frozen job sides')
    if job.get('job_type') not in ('STORYBOARD_EPISODE', 'STORYBOARD_QUALITY'):
        raise ValueError('Image-reference overflow requires its native storyboard owner')
    if context is not None and not marker(context):
        raise ValueError('Image-reference overflow lost its frozen context')
    return True


def _state(segment):
    state = segment.get('end_state') or {}
    return json.loads(state) if isinstance(state, str) else state


def check_saved(segment, job):
    if marker(_state(segment)) != check_job(job):
        raise ValueError('Saved reference-overflow policy differs from native owner')


def request(system, payload, context):
    return (system + '\n' + RULE, payload) if marker(context) and RULE not in system else (system, payload)


def _assets(context):
    return {a['asset_id']: a for a in context.get('global_asset_registry',context.get('related_assets',[]))
            if isinstance(a, dict) and isinstance(a.get('asset_id'), str)}


def _people(segment):
    for i, shot in enumerate(segment.get('shots') or []):
        if not isinstance(shot, dict):
            continue
        for n, person in enumerate(shot.get('visible_characters') or []):
            if isinstance(person, dict):
                yield i, n, person


def issues(segment, context, *, require_prompt=True):
    """Validate the entire declared exception before any validator may use it."""
    from storyboard_v4_render import marker as v4_marker,overflow_issues
    if v4_marker(context):return overflow_issues(segment,context)
    errors = []
    def add(path, message):
        errors.append({'code': 'REFERENCE_OVERFLOW_PLAN', 'path': path, 'message': message})
    state = _state(segment)
    plan = state.get(PLAN)
    claimed = plan is not None or any(MODE in person for _, _, person in _people(segment))
    try:
        active = marker(context)
        saved = marker(state)
    except ValueError as exc:
        add('end_state.' + KEY, str(exc))
        return errors
    if active != saved:
        add('end_state.' + KEY, 'Reference-overflow state must equal its caller-frozen policy')
    if not active:
        if claimed:add('end_state.' + PLAN, 'Legacy task cannot declare text-only image exceptions')
        return errors
    if plan is None:
        if claimed:add('end_state.' + PLAN, 'Text-only person requires the complete API overflow decision')
        return errors
    if not isinstance(plan, dict) or set(plan) != {'candidate_asset_ids', 'text_only_people'}:
        add('end_state.' + PLAN, 'Complete candidate image union and exact text-only people required')
        return errors
    assets = _assets(context)
    candidates = plan.get('candidate_asset_ids')
    selected = plan.get('text_only_people')
    if (not isinstance(candidates, list) or any(not isinstance(a, str) for a in candidates)
            or len(candidates) != len(set(candidates))):
        add('end_state.' + PLAN + '.candidate_asset_ids', 'Unique actual image IDs required')
        return errors
    if len(candidates) <= 6:
        add('end_state.' + PLAN, 'Text-only exception requires more than six actual candidate images')
    if any(assets.get(a, {}).get('asset_type') not in {'LOOK','LOCATION','PROP','VEHICLE'}
           or assets[a].get('definition_status','LOCKED')!='LOCKED' for a in candidates):
        add('end_state.' + PLAN + '.candidate_asset_ids', 'Candidate image must be an actual locked renderable asset')
    if not isinstance(selected, list) or not selected:
        add('end_state.' + PLAN + '.text_only_people', 'API must explicitly select secondary people')
        return errors
    from storyboard_actor_binding import _definition, _names
    from storyboard_group_visual_refs import directory, member_for_name
    groups = directory(list(assets.values()))
    omitted = set()
    keys = set()
    prompt = segment.get('canonical_video_prompt') or ''
    inspect_prompt = require_prompt or bool(prompt)
    occurrences = list(_people(segment))
    for n, item in enumerate(selected):
        path = 'end_state.' + PLAN + f'.text_only_people[{n}]'
        fields = {'character_id','look_id','name','text_description','reason'}
        if not isinstance(item, dict) or set(item) != fields or any(not isinstance(item.get(k),str) or not item[k].strip() for k in fields):
            add(path, 'Exact IDs/name, natural visual description and API selection reason required')
            continue
        cid, look, name = item['character_id'], item['look_id'], item['name']
        key = (cid, look, name)
        if key in keys:add(path, 'Text-only person decision must be unique')
        keys.add(key)
        character = assets.get(cid, {})
        if (character.get('asset_type') != 'CHARACTER' or character.get('definition_status','LOCKED')!='LOCKED'
                or assets.get(look,{}).get('asset_type') != 'LOOK' or assets[look].get('definition_status','LOCKED')!='LOCKED'
                or assets[look].get('parent_asset_id') != cid):
            add(path, 'Text-only person keeps its actual CHARACTER and owned locked LOOK')
            continue
        tier = _definition(character).get('role_tier', character.get('role_tier'))
        if tier not in {'IMPORTANT','ORDINARY'}:
            add(path, 'Only registered secondary people with a known non-lead role may omit images')
        group_match = member_for_name(groups, name)
        group_owner = group_match and group_match[0]['character_id'] == cid and group_match[0]['look_id'] == look
        if name not in _names(character) and not group_owner:
            add(path + '.name', 'Preserve exact registered source name/alias or fixed-group member name')
        wardrobe=state.get('wardrobe_bindings') or []
        records=[row for row in wardrobe if isinstance(row,dict) and row.get('look_id')==look] if isinstance(wardrobe,list) else []
        if (len(records)!=1 or records[0].get('character_id',cid)!=cid
                or any(not isinstance(records[0].get(k),str) or not records[0][k].strip() for k in ('state','reason'))):
            add('end_state.wardrobe_bindings','Keep the omitted person owned LOOK with exact ending clothing state and reason')
        found = [(i,p) for i,_,p in occurrences if (p.get('character_id'),p.get('look_id'),p.get('name')) == key]
        if not found:add(path, 'Text-only person must actually remain visible in the segment')
        for i, person in found:
            shot = segment['shots'][i]
            if person.get(MODE) != 'text_only' or person.get('text_description') != item['text_description']:
                add(f'shots[{i}].visible_characters', 'Retain the exact API text-only decision and visual description')
            direction = shot.get('video_direction') or ''
            if not isinstance(direction,str) or name not in direction or item['text_description'] not in direction:
                add(f'shots[{i}].video_direction', 'Text-only name and visual description must survive in shot directions')
            if isinstance(direction,str) and any(re.search(r'(?<![A-Za-z0-9_])' + re.escape(a) + r'(?![A-Za-z0-9_])',direction) for a in (cid,look)):
                add(f'shots[{i}].video_direction','Text-only directions use names/descriptions, never unbound image IDs')
        if inspect_prompt and (not isinstance(prompt,str) or name not in prompt or item['text_description'] not in prompt):
            add('canonical_video_prompt', 'Text-only name and visual description must survive in execution prose')
        if isinstance(prompt,str) and any(re.search(r'(?<![A-Za-z0-9_])' + re.escape(a) + r'(?![A-Za-z0-9_])', prompt) for a in (cid,look)):
            add('canonical_video_prompt', 'Text-only people use natural names/descriptions, never unbound image/identity IDs')
        omitted.add(look)
    union = {a for shot in segment.get('shots') or [] if isinstance(shot,dict)
             for a in shot.get('visible_asset_ids') or [] if isinstance(a,str)}
    bindings = segment.get('asset_bindings')
    if not isinstance(bindings,list) or any(not isinstance(a,str) for a in bindings):
        add('asset_bindings', 'Actual reference list must contain image IDs')
        bindings=[]
    if omitted & (union | set(bindings)):
        add('asset_bindings', 'An omitted person image cannot also be uploaded or referenced by a shot')
    if set(candidates) != union | omitted:
        add('end_state.' + PLAN + '.candidate_asset_ids', 'Candidate union must equal all actual shot images plus exact omitted person LOOKs')
    if set(bindings) != union or not 1 <= len(bindings) <= 6 or len(bindings) != len(set(bindings)):
        add('asset_bindings', 'Keep one to six unique images exactly matching actual shot image union')
    seen_occurrences=set()
    for i,n,person in occurrences:
        selected_key = (person.get('character_id'),person.get('look_id'),person.get('name'))
        if person.get(MODE)=='text_only':
            occurrence=(i,*selected_key)
            if occurrence in seen_occurrences:add(f'shots[{i}].visible_characters[{n}]','The same text-only source person cannot be duplicated in one shot')
            seen_occurrences.add(occurrence)
        if MODE in person and (person.get(MODE) != 'text_only' or selected_key not in keys):
            add(f'shots[{i}].visible_characters[{n}]', 'Text-only marker requires an exact selected person')
        if person.get('look_id') in omitted and selected_key not in keys:
            add(f'shots[{i}].visible_characters[{n}]', 'Every member using an omitted group/person image needs an explicit text-only decision')
    return errors


def _valid_plan(segment, context):
    return marker(context) and marker(_state(segment)) and _state(segment).get(PLAN) is not None and not issues(segment, context)


def text_only_person(segment, context, shot_index, person):
    if not _valid_plan(segment, context) or person.get(MODE) != 'text_only':return False
    return any((item['character_id'],item['look_id'],item['name']) ==
        (person.get('character_id'),person.get('look_id'),person.get('name'))
        for item in _state(segment)[PLAN]['text_only_people'])


def text_only_voice_allowed(segment, context, line):
    if not isinstance(line,dict) or not _valid_plan(segment,context):return False
    return any(line.get('speaker_asset_id') in (item['character_id'],item['look_id'])
        and line.get('speaker') == item['name']
        for item in _state(segment)[PLAN]['text_only_people'])


def speech_identity(segment, line):
    """Natural speech owner for a previously validated explicit text-only row."""
    state = _state(segment)
    from storyboard_v4_render import STATE as v4_state,POLICY as v4_policy,RENDER_POLICY,compile_enabled
    meta=state.get(v4_state)
    if isinstance(meta,dict) and meta.get('contract')==v4_policy and meta.get('render_contract')==RENDER_POLICY and compile_enabled(segment):
        refs=set(meta.get('text_only_person_refs') or [])
        matches=[row for row in meta.get('text_only_people',[]) if row.get('text_ref') in refs
            and line.get('speaker_asset_id') in (row.get('character_id'),row.get('look_id'))
            and line.get('speaker')==row.get('name')]
        if len(matches)==1:return matches[0]['name']+' ['+matches[0]['text_ref']+']'
    if not marker(state):return None
    plan = state.get(PLAN)
    if not isinstance(plan,dict):return None
    matches = [item for item in plan.get('text_only_people',[]) if isinstance(item,dict)
        and line.get('speaker_asset_id') in (item.get('character_id'),item.get('look_id'))
        and line.get('speaker') == item.get('name')]
    if len(matches) != 1:return None
    item = matches[0]
    return item['name'] + ', described as ' + item['text_description']


def saved_policies(segment):
    state=_state(segment)
    return {KEY:POLICY,**({PLAN:deepcopy(state[PLAN])} if PLAN in state else {})} if marker(state) else {}


def repair_active(candidate, problems, context):
    """Only caller-frozen overflow errors authorize this narrow repair closure."""
    return bool(isinstance(context,dict) and marker(context) and any(
        isinstance(error,dict) and error.get('code') in ('REFERENCE_LIMIT','REFERENCE_OVERFLOW_PLAN')
        for error in problems))


def repair_roots(candidate, problems, context):
    if not repair_active(candidate,problems,context):return []
    roots=['/asset_bindings','/end_state/'+PLAN]
    if isinstance(_state(candidate).get('wardrobe_bindings'),list):roots.append('/end_state/wardrobe_bindings')
    for i,shot in enumerate(candidate.get('shots') or []):
        if not isinstance(shot,dict):continue
        for field in ('visible_asset_ids','visible_characters','video_direction'):
            if field in shot:roots.append(f'/shots/{i}/{field}')
    from storyboard_single_output import metadata_reuse
    if metadata_reuse(context) and isinstance(candidate.get('video_prompt_fields'),dict):
        for field in ('subject_definitions','summary','retention_analysis','overall_soundscape'):
            if field in candidate['video_prompt_fields']:roots.append('/video_prompt_fields/'+field)
        directive=_state(candidate).get('h3_director')
        if isinstance(directive,dict):
            for field in ('summary','overall_soundscape'):
                if directive.get(field)==candidate['video_prompt_fields'].get(field):roots.append('/end_state/h3_director/'+field)
    return roots


def repair_leaf_fields(candidate, problems, context):
    """Force the recorded structural protocol; leaf patches cannot add the plan."""
    if repair_active(candidate,problems,context):
        from v2_text_repair_protocol import ReplanRequired
        raise ReplanRequired('Explicit image overflow requires one recorded reference-plan structural repair')
    return None


def validate_repair_change(base, proposed, context):
    """No overflow repair may change shot count, source spans or speech/identity."""
    from v2_text_repair_protocol import canonical_hash as sha,PatchProtocolError
    old_shots,new_shots=base.get('shots'),proposed.get('shots')
    if not isinstance(old_shots,list) or not isinstance(new_shots,list) or len(old_shots)!=len(new_shots):
        raise PatchProtocolError('Overflow repair must preserve the video segment and shot count')
    for i,(old,new) in enumerate(zip(old_shots,new_shots)):
        if not isinstance(old,dict) or not isinstance(new,dict):raise PatchProtocolError('Overflow repair requires existing typed shots')
        for field in ('start','end','dialogue','scene_instance_key','scene_base_description','end_state_hold_start'):
            if (field in old)!=(field in new) or sha(old.get(field))!=sha(new.get(field)):
                raise PatchProtocolError('Overflow repair changed timing, dialogue, source voice owner or scene',path=f'/shots/{i}/{field}')
        before,after=old.get('visible_characters'),new.get('visible_characters')
        if not isinstance(before,list) or not isinstance(after,list) or len(before)!=len(after):
            raise PatchProtocolError('Overflow repair must preserve every source person and its order')
        for n,(left,right) in enumerate(zip(before,after)):
            if not isinstance(left,dict) or not isinstance(right,dict):raise PatchProtocolError('Overflow repair requires typed original people')
            keep=lambda person:{k:v for k,v in person.items() if k not in (MODE,'text_description')}
            if sha(keep(left))!=sha(keep(right)):
                raise PatchProtocolError('Overflow repair changed a source identity/name/LOOK or identity evidence',path=f'/shots/{i}/visible_characters/{n}')
    original_union={a for shot in old_shots for a in shot.get('visible_asset_ids') or [] if isinstance(a,str)}
    old_plan=_state(base).get(PLAN)
    if isinstance(old_plan,dict) and isinstance(old_plan.get('candidate_asset_ids'),list):
        original_union.update(a for a in old_plan['candidate_asset_ids'] if isinstance(a,str))
    new_plan=_state(proposed).get(PLAN)
    if not isinstance(new_plan,dict) or set(new_plan.get('candidate_asset_ids') or [])!=original_union:
        raise PatchProtocolError('Overflow repair changed the complete original image requirements')
    before_wardrobe=_state(base).get('wardrobe_bindings') or []
    after_wardrobe=_state(proposed).get('wardrobe_bindings') or []
    if any(not any(sha(old)==sha(new) for new in after_wardrobe) for old in before_wardrobe):
        raise PatchProtocolError('Overflow repair changed original clothing continuity')
    probe=deepcopy(proposed)
    probe.pop('canonical_video_prompt',None)  # Rebuilt by the existing compiler, never an API root.
    errors=issues(probe,context,require_prompt=False)
    if errors:raise PatchProtocolError(errors[0]['message'],path=errors[0]['path'])
