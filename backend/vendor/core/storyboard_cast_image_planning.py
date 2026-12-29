"""New-task same-response cast-to-image planning; no extra API or inferred people."""
KEY='storyboard_cast_image_plan_policy'
POLICY='SOURCE_ACTOR_LOCKED_LOOK_SHOT_PLAN_V1'
SCOPES='_verified_cast_visual_scope'
RULE="""SOURCE-ACTOR TO LOCKED-IMAGE PLAN v1, in this SAME storyboard response:
For each shot first distinguish source action performers, silent visible people,
visible listeners, and audible voice owners. Use the existing visible_characters,
visible_asset_ids, dialogue and segment asset_bindings fields, not a duplicate
free-text plan. Every registered visible person, even silent or not currently
speaking, needs the correct source name, CHARACTER owner and selected locked LOOK.
Read that LOOK's saved episode/scene usage; preserve continuous clothing, never
guess a new outfit or ask for a separate wardrobe-planning call. Resolve pronouns
and action giver/receiver from the actual source and established prior scene.
Do not replace a silent actor with the talker or attach an offscreen voice to a
listener. A pictured person must appear in visible_characters and visible_asset_ids;
asset_bindings is the exact ordered union of actual per-shot image references,
including required scene assets. Use no portrait in place of its dressed LOOK.
Directory visual_scope VOICE_ONLY is verified whole-drama offscreen authority:
keep its real CHARACTER in dialogue.speaker_asset_id, its stable source voice
identity and normal caller-assigned S label; never fabricate a LOOK, image,
visible person, or Picture/Subject for it. A person offscreen only in this part
but visible elsewhere retains their normal LOOK plan. ON_SCREEN_REQUIRED means
an image is required conservatively, not proof that a source explicitly shows
the face. Decide the actual shot from its source. Missing/ambiguous ownership
must identify the actual field problem; never choose another person's picture.
The provider supports at most six image references per video, not six required:
when the source needs more, choose a safe earlier cursor/shot boundary and retain
all remaining people/actions for the next segment. Never drop people or truncate
the reference list merely to fit. No second reviewer or paid check is requested.
"""
RULE += """
The supplied episode_wardrobe_schedule.support_assignments are already locked
usage plans for ordinary/important support within their existing outfit counts.
Read their episode/paragraph/occasion intervals and previous end state; do not
re-infer early/middle/late stages, invent a swap at an episode boundary, or use a
special outfit outside its actual source scene. Clothing appearance may be an
authorized design, while its wearing interval still uses real source IDs.
"""
def check_saved(segment,job):
    import json
    state=dict(segment).get('end_state') or {}
    if isinstance(state,str):state=json.loads(state)
    if marker(state)!=check_job(job):raise ValueError('Saved cast plan marker differs from its exact native storyboard owner')


def marker(value):
    if KEY in value and value[KEY]!=POLICY:raise ValueError('Unsupported frozen cast-to-image planning policy')
    return value.get(KEY)==POLICY
def check_job(job,context=None):
    parts=(job.get('payload',{}),job.get('versions',{}))
    if not any(KEY in p for p in parts):
        if context is not None and KEY in context:raise ValueError('Legacy task cannot gain cast planning')
        return False
    if not all(marker(p) for p in parts):raise ValueError('Cast planning requires both frozen job markers')
    if job.get('job_type') not in ('STORYBOARD_EPISODE','STORYBOARD_QUALITY'):raise ValueError('Cast planning requires a native storyboard owner')
    if context is not None and not marker(context):raise ValueError('Cast planning lost its frozen context')
    return True
def request(system,payload,context):
    if not marker(context):return system,payload
    scopes=context.get(SCOPES)
    if not isinstance(scopes,dict):raise ValueError('Cast planning requires native verified scope facts')
    directory=payload.get('project_person_directory')
    if not isinstance(directory,dict):raise ValueError('Cast planning requires the existing person directory')
    updated={}
    for cid,row in directory.items():
        item=dict(row)
        if cid in scopes:
            status=scopes[cid]
            if status not in ('ON_SCREEN','ON_SCREEN_REQUIRED','VOICE_ONLY','UNRESOLVED'):raise ValueError('Unknown verified cast scope')
            item['visual_scope']=status
        updated[cid]=item
    from storyboard_reference_overflow import request as overflow_request,marker as overflow_marker
    rule=RULE
    if overflow_marker(context):
        rule=rule.replace('when the source needs more, choose a safe earlier cursor/shot boundary and retain\nall remaining people/actions for the next segment. Never drop people or truncate\nthe reference list merely to fit.',
            'when the source needs more, keep the video-segment count and complete source\nspan, and apply the explicit secondary-person text-only overflow plan below.\nNever drop a person, action, dialogue or required scene asset.')
    return overflow_request(system+'\n'+rule,{**payload,'project_person_directory':updated},context)
def issues(segment,context):
    if not marker(context):return []
    scopes=context.get(SCOPES)
    if not isinstance(scopes,dict):return [{'code':'CAST_PLAN_SCOPE_MISSING','path':'cast_scope','message':'Native scope facts missing'}]
    assets={a['asset_id']:a for a in context.get('global_asset_registry',[])};errors=[]
    def issue(path,message):errors.append({'code':'CAST_IMAGE_PLAN','path':path,'message':message})
    bindings=segment.get('asset_bindings') or [];union=set()
    for i,shot in enumerate(segment.get('shots') or []):
        if not isinstance(shot,dict):continue
        visible=shot.get('visible_asset_ids') or [];union.update(x for x in visible if isinstance(x,str))
        for n,person in enumerate(shot.get('visible_characters') or []):
            if not isinstance(person,dict):continue
            cid=person.get('character_id');look=person.get('look_id');known=assets.get(cid,{})
            if known.get('asset_type')=='CHARACTER':
                if scopes.get(cid)=='VOICE_ONLY':issue(f'shots[{i}].visible_characters[{n}]','Whole-drama voice-only identity cannot be pictured')
                elif not isinstance(look,str) or assets.get(look,{}).get('asset_type')!='LOOK' or assets[look].get('parent_asset_id')!=cid:
                    issue(f'shots[{i}].visible_characters[{n}].look_id','Every registered visible person needs its own locked dressed LOOK, including silent people')
        for n,line in enumerate(shot.get('dialogue') or []):
            if not isinstance(line,dict):continue
            aid=line.get('speaker_asset_id');a=assets.get(aid,{});cid=a.get('parent_asset_id') if a.get('asset_type')=='LOOK' else aid
            if scopes.get(cid)=='VOICE_ONLY' and (a.get('asset_type')!='CHARACTER' or line.get('voice_mode')=='spoken'):
                issue(f'shots[{i}].dialogue[{n}]','Verified voice-only speech retains exact CHARACTER ownership and offscreen delivery')
    if isinstance(bindings,list) and set(bindings)!=union:issue('asset_bindings','Segment image references must equal the actual shot image union; never add voice-only images or omit a silent person')
    for aid in union|set(x for x in bindings if isinstance(x,str)):
        asset=assets.get(aid,{});cid=asset.get('parent_asset_id') if asset.get('asset_type')=='LOOK' else aid
        if scopes.get(cid)=='VOICE_ONLY':issue('visible_asset_ids/asset_bindings','A whole-drama voice-only identity is not an image reference: '+aid)
    return errors


def saved_unbound_voice_allowed(authority,segment,line):
    if not authority or not isinstance(line,dict):return False
    cid=line.get('speaker_asset_id');assets=authority['assets'];asset=assets.get(cid,{})
    if cid not in authority['voice_only'] or asset.get('asset_type')!='CHARACTER' or line.get('voice_mode') not in ('off_screen','voice_over'):
        return False
    if authority['names'].get(str(line.get('speaker','')).strip().casefold())!={cid}:return False
    image_ids={cid}|{aid for aid,a in assets.items() if a.get('asset_type')=='LOOK' and a.get('parent_asset_id')==cid}
    if image_ids & set(segment.get('asset_bindings') or []):return False
    for shot in segment.get('shots') or []:
        if not isinstance(shot,dict):continue
        if image_ids & set(shot.get('visible_asset_ids') or []):return False
        for person in shot.get('visible_characters') or []:
            if isinstance(person,dict) and (person.get('character_id')==cid or person.get('look_id') in image_ids):return False
    return True


def saved_policies(segment):
    """Exact small cache/request identity; native ownership is checked by caller."""
    import json
    from storyboard_source_audio_policy import marker as audio_marker,KEY as audio_key,POLICY as audio_policy
    state=segment.get('end_state') or {}
    if isinstance(state,str):state=json.loads(state)
    cast,audio=marker(state),audio_marker(state)
    if cast!=audio:raise ValueError('Saved cast/audio policy pair incomplete')
    from storyboard_reference_overflow import saved_policies as overflow_policies
    return {**({KEY:POLICY,audio_key:audio_policy} if cast else {}),**overflow_policies(segment)}
