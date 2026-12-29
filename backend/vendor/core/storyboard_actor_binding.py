"""New task's exact locked-person links; never guesses aliases or swaps people."""
from copy import deepcopy
import json
import re
KEY='storyboard_actor_binding_policy'
LEGACY_POLICY='EXPLICIT_PERSON_REFERENCE_V1'
POLICY='EXPLICIT_PERSON_REFERENCE_V2'
SUPPORTED=(LEGACY_POLICY,POLICY)
def validate_marker(value):
    if KEY in value and value[KEY] not in SUPPORTED:raise ValueError('Unsupported frozen storyboard actor binding policy')
    return value.get(KEY) in SUPPORTED
def enabled(context):return validate_marker(context)
def _definition(a):
    value=a.get('definition') or {}
    if isinstance(value,str):
        try:value=json.loads(value)
        except (ValueError,TypeError):return {}
    return value if isinstance(value,dict) else {}
def _names(a):
    d=_definition(a);aliases=d.get('aliases')
    aliases=aliases if isinstance(aliases,list) else []
    values=[a.get('name'),d.get('source_name'),d.get('character_name'),*aliases]
    return list(dict.fromkeys(x.strip() for x in values if isinstance(x,str) and x.strip()))
def catalog(assets,rows):
    by_id={a['asset_id']:a for a in assets};result=deepcopy(rows)
    for row in result:
        if row.get('asset_type')!='LOOK':continue
        look=by_id.get(row['asset_id'],{});cid=look.get('parent_asset_id');parent=by_id.get(cid,{})
        if parent.get('asset_type')!='CHARACTER':continue
        row['character_source']={'character_id':cid,'names':_names(parent)}
        definition=_definition(parent)
        for k in ('identity_key','form_identity','visual_form'):
            if k in definition:row['character_source'][k]=deepcopy(definition[k])
    return result
RULE='''PERSON REFERENCE OWNERSHIP v1: Decide the action performer, voice owner
and visible listener separately from source evidence for EACH shot. A visible
listener is not the off-screen speaker; internal OS belongs to its source owner
with no lip movement. Do not borrow the first visible person's LOOK for a line.
project_person_directory maps each CHARACTER ID to its original names/aliases.
character_source on a LOOK/index row identifies its exact CHARACTER ID; look up
the directory instead of assuming that a title names another person.
The selected LOOK details give its exact locked CHARACTER parent and original
names/aliases; identical occupations or similar translated names are not proof.
For each visible person return visible_characters[{name,look_id,character_id}]
with the correct source name and that LOOK's exact parent. For every registered
speaker set dialogue.speaker_asset_id to that person's actual LOOK or CHARACTER,
not the listener. A spoken visible speaker must be visible in that shot; use
off_screen only when the source/staging truly puts the voice owner off-screen.
Keep actions, contact and object transfers attached to the same exact person ID
in shot.video_direction and canonical detailed_description. Distinguish giver
and receiver; preserve silent people's identities. Do not guess Picture/Subject
numbers: use real project IDs and let the actual uploaded image order assign
them. Original names/aliases are source data; never invent a local identity PASS.
'''
def request(system,payload,context):
    if not enabled(context):return system,payload
    directory={}
    for a in context.get('global_asset_registry',[]):
        if a.get('asset_type')=='CHARACTER':
            directory[a['asset_id']]={'names':_names(a)}
            definition=_definition(a)
            if definition.get('role_tier') in ('LEAD','IMPORTANT','ORDINARY'):
                directory[a['asset_id']]['role_tier']=definition['role_tier']
            if definition.get('lead_role') is not None:
                directory[a['asset_id']]['lead_role']=definition['lead_role']
            for k in ('identity_key','form_identity','visual_form'):
                if k in definition:directory[a['asset_id']][k]=deepcopy(definition[k])
    rule=RULE
    if context.get(KEY)==POLICY:rule+=RULE_V2
    from storyboard_cast_image_planning import request as plan_request
    return plan_request(system+'\n'+rule,{**payload,'project_person_directory':directory},context)
def _legacy_issues(segment,context):
    if not enabled(context):return []
    assets=context['global_asset_registry'];by_id={a['asset_id']:a for a in assets};names={}
    for a in assets:
        if a.get('asset_type')=='CHARACTER':
            for name in _names(a):names.setdefault(name.casefold(),set()).add(a['asset_id'])
    def parent(aid):
        a=by_id.get(aid,{}) if isinstance(aid,str) else {}
        return a.get('parent_asset_id') if a.get('asset_type')=='LOOK' else a.get('asset_id') if a.get('asset_type')=='CHARACTER' else None
    result=[]
    def add(path,msg):result.append({'code':'PERSON_REFERENCE_OWNER','path':path,'message':msg})
    for index,shot in enumerate(segment.get('shots') or []):
        if not isinstance(shot,dict):continue
        visible={parent(aid) for aid in shot.get('visible_asset_ids',[]) if parent(aid)}
        for n,person in enumerate(shot.get('visible_characters') or []):
            if not isinstance(person,dict):continue
            path=f'shots[{index}].visible_characters[{n}]';chosen=parent(person.get('look_id'))
            declared=person.get('character_id');known=names.get(str(person.get('name','')).strip().casefold(),set())
            if chosen and declared is not None and chosen!=declared:add(path,'Chosen LOOK belongs to a different declared CHARACTER; do not swap identities')
            if len(known)==1 and chosen and chosen not in known:add(path,'Exact source name/alias conflicts with the selected LOOK parent')
            if chosen and chosen not in visible:add(path,'Declared visible person is not in this shot visible references')
        for n,line in enumerate(shot.get('dialogue') or []):
            if not isinstance(line,dict):continue
            path=f'shots[{index}].dialogue[{n}].speaker_asset_id';chosen=parent(line.get('speaker_asset_id'))
            known=names.get(str(line.get('speaker','')).strip().casefold(),set())
            if len(known)==1 and chosen not in known:add(path,'Exact registered speaker name/alias requires its own CHARACTER or LOOK; never borrow a listener')
            if line.get('voice_mode')=='spoken' and chosen and chosen not in visible:add(path,'Visible spoken voice owner is absent from shot references; preserve real off-screen/OS ownership')
    return result


RULE_V2='\nPERSON REFERENCE OWNERSHIP v2: Every visible registered LOOK must have exactly matching visible_characters name, look_id and its CHARACTER parent. A CHARACTER-only image is permitted only when that exact CHARACTER ID is visible and no LOOK substitutes for it. Never use a LOCATION/PROP as a person. Unregistered incidental people may have null IDs; do not invent asset cards. Speaker labels may use only a canonical registered name/alias with optional voice annotation (OS/VO/画外音/内心), and must keep their true owner ID. Ambiguous shared names never justify guessing or swapping owners. Action prose remains your source-grounded responsibility; local format checks do not infer semantic action ownership.\n'

_VOICE_TAG=re.compile(r'\s*(?:[（(]\s*(?:O\.?S\.?|V\.?O\.?|画外音|内心|内心独白|旁白)\s*[）)])\s*$',re.I)

def issues(segment,context):
    if not enabled(context):return []
    if context.get(KEY)==LEGACY_POLICY:return _legacy_issues(segment,context)
    assets=context.get('global_asset_registry') or []
    by_id={a['asset_id']:a for a in assets if isinstance(a,dict) and a.get('asset_id')}
    names={}
    for a in by_id.values():
        if a.get('asset_type')=='CHARACTER':
            for name in _names(a):names.setdefault(name.casefold(),set()).add(a['asset_id'])
    from storyboard_source_speech import enabled as source_enabled, _name_ids as source_person_ids, identity_groups
    source_policy=source_enabled(context)
    def ambiguous(known):return source_policy and len(identity_groups(known,context))>1
    def known_name(value):
        if not isinstance(value,str):return set()
        name=value.strip().casefold()
        clean=name if name in names else _VOICE_TAG.sub('',name).strip()
        if source_policy:return source_person_ids(clean,context)
        if name in names:return names[name]
        return names.get(clean,set())
    def parent(aid):
        a=by_id.get(aid,{}) if isinstance(aid,str) else {}
        if a.get('asset_type')=='CHARACTER':return aid
        if a.get('asset_type')=='LOOK':
            cid=a.get('parent_asset_id')
            if isinstance(cid,str) and by_id.get(cid,{}).get('asset_type')=='CHARACTER':return cid
        return None
    result=[]
    def add(path,msg):result.append({'code':'PERSON_REFERENCE_OWNER','path':path,'message':msg})
    shots=segment.get('shots') if isinstance(segment,dict) else None
    for index,shot in enumerate(shots if isinstance(shots,list) else []):
        if not isinstance(shot,dict):continue
        path=f'shots[{index}]'
        ids=shot.get('visible_asset_ids')
        ids=ids if isinstance(ids,list) else []
        visible_ids={a for a in ids if isinstance(a,str)}
        visible={parent(a) for a in visible_ids if parent(a)}
        declared_ids=set()
        people=shot.get('visible_characters')
        for n,person in enumerate(people if isinstance(people,list) else []):
            if not isinstance(person,dict):continue
            pp=path+f'.visible_characters[{n}]'
            look=person.get('look_id');cid=person.get('character_id');known=known_name(person.get('name'))
            chosen=parent(look)
            if look is not None:
                if not isinstance(look,str) or by_id.get(look,{}).get('asset_type')!='LOOK' or not chosen:
                    add(pp+'.look_id','Person LOOK must reference an actual LOOK with an actual CHARACTER parent');continue
                if not isinstance(cid,str) or by_id.get(cid,{}).get('asset_type')!='CHARACTER' or chosen!=cid:
                    add(pp+'.character_id','Visible LOOK requires its exact registered CHARACTER parent')
                selected=look
            elif cid is not None:
                chosen=parent(cid)
                if not isinstance(cid,str) or by_id.get(cid,{}).get('asset_type')!='CHARACTER' or chosen!=cid:
                    add(pp+'.character_id','CHARACTER-only person must use an actual CHARACTER ID');continue
                selected=cid
            else:
                if known:add(pp,'Registered visible person requires its real LOOK/CHARACTER reference')
                continue
            if ambiguous(known):add(pp,'Ambiguous source name refers to different locked identities; do not guess from the selected LOOK')
            if not known:add(pp,'Registered visible person requires its exact canonical name or source alias')
            if known and chosen not in known:add(pp,'Source name/alias conflicts with selected person; ambiguous names cannot identify another person')
            from storyboard_reference_overflow import text_only_person
            text_only=text_only_person(segment,context,index,person)
            if selected not in visible_ids and not text_only:add(pp,'Declared visible person is absent from this shot exact image references')
            declared_ids.add(selected)
        for aid in visible_ids:
            if parent(aid) and aid not in declared_ids:
                add(path+'.visible_characters','Every visible registered LOOK/CHARACTER image requires its matching person entry: '+aid)
        lines=shot.get('dialogue')
        for n,line in enumerate(lines if isinstance(lines,list) else []):
            if not isinstance(line,dict):continue
            lp=path+f'.dialogue[{n}].speaker_asset_id';aid=line.get('speaker_asset_id');chosen=parent(aid);known=known_name(line.get('speaker'))
            if ambiguous(known):add(lp,'Ambiguous speaker label refers to different locked identities; source must identify its owner')
            if chosen and not known:add(lp,'Registered voice reference requires its canonical name or exact source alias')
            if aid is not None and chosen is None:add(lp,'Voice reference must identify an actual CHARACTER or LOOK with a valid CHARACTER parent')
            if known and chosen not in known:add(lp,'Registered speaker requires its own person reference; never borrow a listener')
            from storyboard_reference_overflow import text_only_voice_allowed
            if line.get('voice_mode')=='spoken' and chosen and chosen not in visible and not text_only_voice_allowed(segment,context,line):
                add(lp,'Spoken visible voice owner is absent from visible references; preserve true off-screen/internal ownership')
    from storyboard_cast_image_planning import issues as plan_issues
    result.extend(plan_issues(segment,context))
    from storyboard_reference_overflow import issues as overflow_issues
    result.extend(overflow_issues(segment,context))
    return result
