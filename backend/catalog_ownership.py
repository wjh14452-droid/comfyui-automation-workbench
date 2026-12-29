"""Resolve batch-local keys and confirmed, uninterrupted generic speakers."""
import re
from collections import Counter
from .snapshot_copy import copy_data
from .missing_look import definition, _source_blocks
from .catalog_scope_evidence import contextual_role, _name_key, _person_names

_PREFIX={'CHARACTER':'CHR','LOCATION':'LOC','LOOK':'LOOK','PROP':'PROP','GROUP':'GRP','VOICE':'VOICE'}


def speaker_deliveries(payload, prior):
    """Reuse only named, writable individual identities, never a silent crowd.

    A new source label cannot be introduced through a range update because
    existing_updates cannot write names or aliases. This is a structural
    requirement, not a local choice between two people with the same name.
    """
    writable=set(payload.get('writable_existing_asset_ids') or ())
    targets=[t for t in payload.get('source_asset_targets',()) if
             t.get('code')=='UNLINKED_SOURCE_SPEAKER' and t.get('source_name')
             and t.get('source_evidence_ids') and t.get('speaker_scope') in
             ('individual_on_camera','individual_off_camera','mixed_individual')]
    if not targets or not prior:return
    people={}
    for a in prior:
        if a.get('asset_type')!='CHARACTER' or a['asset_id'] not in writable:continue
        info=definition(a)
        if info.get('crowd_reference') is True or info.get('group_visual_policy'):continue
        for name in _person_names(a):people.setdefault(name,[]).append(a['asset_id'])
    for t in targets:
        choices=people.get(_name_key(t['source_name']),[])
        t['candidate_person_ids']=list(dict.fromkeys(choices))
        t['identity_delivery']='reuse_or_create' if choices else 'create_character'


def next_id(used,prefix):
    pattern=re.compile(re.escape(prefix)+r'_(\d{1,9})')
    last=max((int(m[1]) for aid in used if (m:=pattern.fullmatch(aid))),default=0)
    return f'{prefix}_{last+1:03d}'


def attach(request, prior):
    """Offer free starting points, never the hidden descriptions of other episodes."""
    payload=request['payload']
    speaker_deliveries(payload, prior)
    used={row.get('asset_id','') for row in prior}
    heads={kind:next_id(used,prefix) for kind,prefix in _PREFIX.items()}
    payload['new_id_starts']=heads
    request['system']+=('\nnew_assets各类新编号从new_id_starts中对应起点递增，人物与本人造型的parent_asset_id一致。'
        '所有existing_assets、reserved_asset_ids中的编号均已占用，不是新编号。仅复用或追加范围时用existing_updates，每个编号一条。'
        '主持人、保镖、助理、观众等通用称谓按每个发声场次至少列一个本人原对白编号，'
        '同人跨场复用同一身份并合并各场证据。同称谓的画外、群像与独立发言按原文分别判断。'
        '一个地点覆盖原稿中的几个局部场标题时，主名以外的完整地点名称逐个填definition.aliases，附相应场标题编号。')
    return request


def _contained(obj, value):
    if isinstance(obj,dict):return any(_contained(v,value) for v in obj.values())
    if isinstance(obj,list):return any(_contained(v,value) for v in obj)
    return obj==value


def allocate(prior, obj):
    """Resolve only unambiguous keys on a private delta, never modify a frozen ID.

    In a base batch a new person's own LOOK may point at its temporary key.
    Reject keys used for updates or group links, multiple possible owners and
    same-name collisions. They carry semantics an allocator cannot decide.
    """
    assets=obj.get('new_assets') or []
    if not prior or not assets or not all(isinstance(r,dict) and isinstance(r.get('asset_id'),str)
                                              for r in assets):return obj,[]
    existing={r['asset_id']:r for r in prior}
    counts=Counter(x['asset_id'] for x in assets)
    clashes=set(existing)&set(counts)
    if not clashes:return obj,[]
    taken=set(existing)|set(counts)
    renames={}
    for row in assets:
        aid=row['asset_id']
        kind=row['asset_type']
        if (aid not in clashes or counts[aid]!=1 or kind not in _PREFIX
                or _contained(obj.get('existing_updates'),aid)):continue
        stored=existing[aid]
        if stored['asset_type']==kind:
            if kind=='CHARACTER':
                left,right=_person_names(row),_person_names(stored)
                if not left or not right or left&right:continue
            elif kind=='LOOK':
                if row.get('parent_asset_id')==stored.get('parent_asset_id') and row.get('parent_asset_id') not in renames:continue
            elif not row.get('name') or row.get('name')==stored.get('name'):continue
        if any(_contained(item.get('definition'),aid) for item in assets):continue
        linked=[a for a in assets if a.get('parent_asset_id')==aid]
        if linked:
            if kind!='CHARACTER' or not all(a.get('asset_type')=='LOOK' and
                    _name_key(definition(a).get('character_name')) in _person_names(row) for a in linked):continue
        prefix=_PREFIX[kind]
        high=max((int(m[1]) for k in taken if (m:=re.fullmatch(prefix+r'_(\d{1,9})',k))),default=0)
        fresh=f'{prefix}_{high+1:03d}'
        if fresh in taken:continue
        renames[aid]=fresh
        taken.add(fresh)
    # Keep the conventional human-readable LOOK_CHRnnn_A label aligned too.
    for row in assets:
        owner=row.get('parent_asset_id')
        if row['asset_type']!='LOOK' or owner not in renames:continue
        aid=row['asset_id']
        if counts[aid]!=1 or _contained(obj.get('existing_updates'),aid):continue
        m=re.fullmatch(r'LOOK_(CHR_?)([0-9]+)(_.*)',aid)
        if not m or owner.replace('_','')!='CHR'+m[2] or not renames[owner].startswith('CHR_'):continue
        fresh='LOOK_'+m[1]+renames[owner][4:]+m[3]
        if fresh not in taken and not any(_contained(x.get('definition'),aid) for x in assets):
            renames[aid]=fresh
            taken.add(fresh)
    if not renames:return obj,[]
    result=copy_data(obj)
    for row in result['new_assets']:
        row['asset_id']=renames.get(row['asset_id'],row['asset_id'])
        owner=row.get('parent_asset_id')
        if owner in renames:row['parent_asset_id']=renames[owner]
    return result,[{'code':'allocated_batch_asset_id','temporary_id':a,'asset_id':b}for a,b in renames.items()]


def named_zones(obj,prior,sources):
    """Only project a named zone the model expressly included and cited."""
    from .catalog_scope_evidence import _heading_places,physical_key,_location_names
    from .missing_look import _evidence
    blocks=_source_blocks(sources)
    audit=[]
    locations=[x for x in obj.get('new_assets',[]) if x.get('asset_type')=='LOCATION']
    occupied={n for row in [*prior,*locations] if row.get('asset_type')=='LOCATION' for n in _location_names(row)}
    refs={row['asset_id']:_evidence(row,blocks) for row in locations}
    claims=Counter(ref for group in refs.values() for ref in set(group))
    for row in locations:
        fields=definition(row)
        primary=physical_key(fields.get('source_name') or row.get('name'))
        if not primary:continue
        described=(row.get('description') or '')+' '+(fields.get('description')or '')
        headings=[]
        for ref in refs[row['asset_id']]:
            eid,pid=ref.split(':',1)
            block=blocks[eid][pid]
            if block.get('kind')!='scene' or block.get('uncertain') or block.get('analysis_only'):continue
            labels=_heading_places(block,blocks[eid])
            if len(labels)!=1:continue
            m=re.search(r'（(内|外)）$',labels[0])
            if m:headings.append((ref,physical_key(labels[0]),m[1]))
        for ref,key,mode in headings:
            if (claims[ref]!=1 or key in occupied or not key.startswith(primary) or
                not any(k==primary and where==mode for _,k,where in headings)):continue
            suffix=key[len(primary):].lstrip('·')
            if suffix not in ('休息区','用餐区','观众席','等候区','接待区','舞台区','入口处','前排','后排'):continue
            if suffix not in described or re.search(r'(?:不含|不包括|没有|不设|无|另设|分离|独立)[^，。；]{0,8}'+re.escape(suffix),described):continue
            fields['aliases']=list(dict.fromkeys([*(fields.get('aliases')or []),key]))
            occupied.add(key)
            audit.append({'code':'grounded_named_zone','asset_id':row['asset_id'],'source_ref':ref,'alias':key})
    return audit


_CUT=re.compile(r'次日|翌日|隔天|天后|年后|小时后|稍后|闪回|回忆|梦境|换班|新任|接替|接任|换人|另换|顶班|交班|新来的|换了人|换届|离职|死去|次年|next day|later|flashback|shift change|newly appointed',re.I)


def consecutive_speakers(catalog,sources):
    """Only a unique, already speaking person in adjacent matching scenes qualifies."""
    from source_voice_syntax_v4 import block_voice_source, DEVICE_VOICE, OFF_CAMERA_PERSON
    from .source_content import _speaker_catalog_index, collective_speech
    blocks=_source_blocks(sources)
    index=_speaker_catalog_index(catalog,blocks)
    collective=collective_speech(catalog,blocks)
    actors={row['asset_id']:row for row in catalog if row['asset_type']=='CHARACTER'}
    audit=[]
    def scene_info(rows):
        title=rows[0][1].get('text') or ''
        name=re.sub(r'^\s*\d+\s*[-–—.]\s*\d+\s*','',title).strip()
        members=set()
        spoken={}
        context=[]
        for ref,b in rows:
            if b.get('analysis_only') or b.get('uncertain'):continue
            text=b.get('text','').strip()
            if b.get('kind') in ('scene','action','context','cast'):context.append(text)
            if b.get('kind') in ('context','cast'):
                line=re.match(r'^(?:人物(?:名单|表)?|出场人物|cast|characters)\s*[:：]\s*(.*)',text,re.I)
                if line:members.update(_name_key(x) for x in re.split('[、，,；;]',line[1]) if x.strip())
            if b.get('kind')=='dialogue' and ref not in collective and contextual_role(b.get('speaker') or ''):
                mode=block_voice_source(b)
                if mode not in (DEVICE_VOICE,OFF_CAMERA_PERSON):
                    spoken.setdefault((_name_key(b['speaker']),mode),[]).append(ref)
        return name,members,spoken,' '.join(context)
    for eid,episode in blocks.items():
        scenes=[]
        for n,b in episode.items():
            if b.get('kind')=='scene':scenes.append([])
            if scenes:scenes[-1].append((eid+':'+n,b))
        prev=None
        for rows in scenes:
            now=scene_info(rows)
            if prev and now[0] and now[0]==prev[0] and not _CUT.search(now[3]+' '+prev[3]):
                common=now[1]&prev[1]
                for key,refs in now[2].items():
                    label=key[0]
                    owners=index.names.get(label,())
                    if len(owners)!=1 or key not in prev[2] or label not in common or len(common-{label})<2:continue
                    owner=owners[0]
                    if owner in index.voice_only or owner in index.screen:continue
                    if re.search(r'(?:另[一位名个]*|第二[位名个]?|两名|多名|新来的|顶替|代班|another\s+|second\s+)[^，。；、\n]{0,6}'+re.escape(label),prev[3]+' '+now[3],re.I):continue
                    anchors=index.evidence[owner]
                    if not anchors.intersection(prev[2][key]) or any(index.scenes.get(r)==index.scenes[refs[0]] for r in anchors):continue
                    episode_ids=(definition(actors[owner]).get('usage_rules') or {}).get('episode_ids') or []
                    if episode_ids and eid not in episode_ids:continue
                    actor=actors[owner]
                    actor['evidence']=list(dict.fromkeys([*(actor.get('evidence')or []),refs[0]]))
                    anchors.add(refs[0])
                    audit.append({'code':'same_event_speaker_evidence','person_ref':owner,'source_ref':refs[0]})
            prev=now
    return audit
