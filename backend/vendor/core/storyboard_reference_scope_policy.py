"""Frozen three-reference review; generation instructions are not content gates.

The existing transport, immutable acceptance and save transaction own authority.
This module never changes source, budgets, historical candidates or receipts.
"""
from copy import deepcopy
import hashlib
import json
import math
import re

KEY='storyboard_content_review_policy'
POLICY='REFERENCE_SCOPE_ONLY_V1'
CHECKED=('speaker_ownership','person_references','scene_references')
NOT_REVIEWED=('dialogue_wording_or_coverage','plot_or_action_coverage','action_order',
 'relative_shot_action_dialogue_timing','voice_mode_fidelity','language_style',
 'music_content','prop_importance','previous_episode_content_acceptance')

def sha(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()

def marker(value):
    if KEY in value and value[KEY]!=POLICY:raise ValueError('Unsupported frozen reference review policy')
    return value.get(KEY)==POLICY

def check_job(job,context=None):
    p,v=job.get('payload',{}),job.get('versions',{})
    if KEY not in p and KEY not in v:
        if context is not None and KEY in context:raise ValueError('Old task cannot acquire reference review')
        return False
    if not marker(p) or not marker(v):raise ValueError('Reference review differs from frozen task versions')
    if context is not None and not marker(context):raise ValueError('Reference review context lost its frozen policy')
    return True

def segment_enabled(segment):
    state=segment.get('end_state') if isinstance(segment,dict) else None
    if isinstance(state,str):state=json.loads(state)
    return marker(state) if isinstance(state,dict) else False

def dialogue_lines(segment):
    """Read actual owners/words. Relative timing is not an ownership verdict."""
    shots=segment.get('shots') or []
    if isinstance(shots,str):shots=json.loads(shots)
    rows=[]
    for si,shot in enumerate(shots,1):
        for line in shot.get('dialogue') or []:
            if (not isinstance(line,dict) or not isinstance(line.get('speaker'),str) or not line['speaker'].strip()
                or not isinstance(line.get('text'),str) or not line['text'].strip()
                or line.get('voice_mode') not in {'spoken','off_screen','voice_over','internal'}):
                raise ValueError('Structured voice owner, text and supported delivery channel required')
            rows.append({'shot':si,**line})
    return rows

def _source_utterances(context,end):
    from storyboard_source_speech import source_interval
    try:return source_interval(context,end).get('utterances',[])
    except (ValueError,TypeError,KeyError,IndexError):return []

def speaker_findings(candidate,context,end):
    """Unique source attribution checks owners, not wording/order/completeness."""
    from storyboard_source_speech import _same_owner
    source=_source_utterances(context,end);errors=[];pending=[];owners=[]
    for si,shot in enumerate(candidate.get('shots',[])):
        for di,line in enumerate(shot.get('dialogue',[])):
            if not isinstance(line,dict):continue
            path=f'shots[{si}].dialogue[{di}]'
            anchor=line.get('source_paragraph_id')
            if anchor is None and isinstance(line.get('source_ref'),dict):anchor=line['source_ref'].get('paragraph_id')
            found=[u for u in source if u.get('paragraph_id')==anchor] if anchor is not None else [u for u in source if u.get('text','').strip()==line.get('text','').strip()]
            labels={u.get('speaker') for u in found if isinstance(u.get('speaker'),str)}
            # Multiple explicit aliases for the same owner are not ambiguity.
            definite=bool(labels) and all(_same_owner(a,b,context) for a in labels for b in labels)
            if definite:
                expected=next(iter(labels));owners.append({'path':path,'owner':expected})
                if not _same_owner(line.get('speaker',''),expected,context):
                    errors.append({'code':'SPEAKER_OWNER','path':path+'.speaker','message':'Dialogue belongs to a different original speaker','expected_speaker':expected})
            else:pending.append(path)
    return errors,pending,owners

def body_findings(candidate,context):
    """Inspect actual execution prose as well as structured reference lists.

    Mechanical ID/parent contradictions are facts. Natural-language identity
    claims that cannot be tied uniquely to the real bindings go to the same
    native three-reference verdict, never to a guessed local PASS.
    """
    from storyboard_actor_binding import _names
    assets={a['asset_id']:a for a in context['global_asset_registry']}
    bindings=set(candidate.get('asset_bindings',[]));allowed=set(bindings)
    def owner(aid):
        a=assets.get(aid,{})
        return a.get('parent_asset_id') if a.get('asset_type')=='LOOK' else aid if a.get('asset_type')=='CHARACTER' else None
    names={}
    for aid,a in assets.items():
        if a.get('asset_type')=='CHARACTER':
            for name in _names(a):names.setdefault(name,set()).add(aid)
    for shot in candidate.get('shots',[]):
        people=shot.get('visible_characters')
        for person in people if isinstance(people,list) else []:
            if isinstance(person,dict):
                allowed.update(a for a in (person.get('character_id'),person.get('look_id')) if a)
        for line in shot.get('dialogue',[]):
            if isinstance(line,dict) and line.get('speaker_asset_id'):allowed.add(line['speaker_asset_id'])
    used_scenes={shot.get('scene_instance_key') for shot in candidate.get('shots',[])}
    for key,ids in context.get('scene_location_bindings',{}).items():
        if key in used_scenes:allowed.update(ids)
    logical=candidate.get('end_state',{}).get('_logical_scene',{})
    if isinstance(logical,dict) and logical.get('location_asset_id'):allowed.add(logical['location_asset_id'])
    for aid in tuple(allowed):
        if owner(aid):allowed.add(owner(aid))
    texts=[]
    for si,shot in enumerate(candidate.get('shots',[])):
        for key in ('video_direction','camera_direction','staging'):
            if isinstance(shot.get(key),str):texts.append((f'shots[{si}].{key}',shot[key]))
    actions=candidate.get('source_actions')
    for ai,action in enumerate(actions if isinstance(actions,list) else []):
        if isinstance(action,dict) and isinstance(action.get('action_direction'),str):texts.append((f'source_actions[{ai}].action_direction',action['action_direction']))
    if isinstance(candidate.get('canonical_video_prompt'),str):texts.append(('canonical_video_prompt',candidate['canonical_video_prompt']))
    errors=[];pending=[]
    for path,text in texts:
        # Mentioning another character inside spoken words does not require
        # that mentioned person to be visible. Actual voice ownership has its
        # own source check and native fallback.
        prose=re.sub(r'<d\b[^>]*>.*?</d\s*>','',text,flags=re.I|re.S)
        if re.search(r'<\s*(?:Picture|Subject)\s*\d+\s*>',prose,re.I):
            errors.append({'code':'PERSON_REFERENCE','path':path,'message':'Use actual project IDs; uploaded Picture/Subject order is assigned by the caller'})
        ids=set(re.findall(r'(?<![A-Za-z0-9_])(?:LOOK|CHR|LOC|PROP|VEH)_[A-Za-z0-9]+(?![A-Za-z0-9_])',prose))
        for aid in sorted(ids):
            code='SCENE_REFERENCE' if aid.startswith('LOC_') else 'PERSON_REFERENCE' if aid.startswith(('LOOK_','CHR_')) else 'BINDING_INVALID'
            if aid not in assets or aid not in allowed:
                errors.append({'code':code,'path':path,'message':'Actual prompt reference must match a real bound image or its verified text-only/off-screen/scene exception','asset_id':aid})
        mentioned={name:owners for name,owners in names.items() if re.search(r'(?<![A-Za-z0-9_])'+re.escape(name)+r'(?![A-Za-z0-9_])',prose,re.I)}
        person_ids={aid for aid in ids if owner(aid)}
        for aid in person_ids:
            for name,owners in mentioned.items():
                # Only a complete identity clause is a mechanical equality.
                # Possessives/relations/longer names remain native questions.
                formal=(re.search(r'(?<!\w)'+re.escape(aid)+r'\s*(?:is|as|=|:|named|called|\(|（)\s*'+re.escape(name)+r'(?=\s*(?:$|[!?;,，。！？；:：)）]|\.(?:\s|$)))',prose,re.I)
                    or re.search(r'(?<!\w)'+re.escape(name)+r'\s*[（(]\s*'+re.escape(aid)+r'\s*[)）]',prose,re.I))
                if formal and owner(aid) not in owners:
                    errors.append({'code':'PERSON_REFERENCE','path':path,'message':'Actual prompt assigns a real LOOK/CHARACTER to another registered person','asset_id':aid})
        named_owners=set().union(*mentioned.values()) if mentioned else set()
        reference_owners={owner(aid) for aid in person_ids}
        allowed_owners={owner(aid) for aid in allowed if owner(aid)}
        # A single exact registered name and its one real bound parent is a
        # local reference fact. Multi-person prose/cross-identification and
        # unbound names require semantic reference adjudication only.
        if (named_owners and (not named_owners<=allowed_owners or len(named_owners|reference_owners)>1)
            or person_ids and not mentioned and (re.search(r'\b(?:is|as|named|called)\b',prose,re.I)
                or any(re.search(r'[（(]\s*'+re.escape(aid)+r'\s*[)）]',prose) for aid in person_ids))):pending.append(path)
    return errors,list(dict.fromkeys(pending))

GENERATION_RULE='''Generate the complete original plot, original dialogue verbatim, every action and screen message, true holders and speakers, natural timing and no music. These are generation instructions; content acceptance reviews ONLY dialogue speaker ownership, person references and scene references. Do not invent review PASS. Use the locked names/aliases, LOOK parents, group members, OS/internal voice owners and caller scene references. Ordinary props stay inline unless their frozen asset policy says plot critical. Every shot has real visible_asset_ids and visible_characters, structured dialogue with speaker_asset_id and voice_mode, and scene_instance_key. Preserve existing group/voice-only/person-close-up and secondary-person text-only image-overflow exceptions; never invent assets. Return a structured segment with schema_version=2, duration, shots, asset_bindings, end_state, camera_direction/staging or video_direction and actual video_prompt_fields. Keep all required generation instructions even though wording/coverage/timing/style/music are not audited. A dialogue may carry its original source_paragraph_id for owner attribution; it is not a word-for-word or coverage verdict.'''

def _audit_binding(job,candidate,context,end,pending):
    return {KEY:POLICY,'candidate_hash':sha(candidate),'source_hash':sha(context['production_script']),
      'versions_hash':sha(job['versions']),'source_start':context['source_cursor'],'source_end':end,'pending_paths':pending}

