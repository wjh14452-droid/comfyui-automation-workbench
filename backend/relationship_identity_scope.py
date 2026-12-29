"""Project source-backed group actions, separately from individual speakers."""
import re
from .missing_look import _source_blocks, _evidence, definition
from .catalog_scope_evidence import source_scene_index, _heading_places

_COUNT={'两':2,'二':2,'三':3,'四':4,'五':5,'六':6,'七':7,'八':8,'九':9,'十':10}


def _confirmed(block):
    return not (block.get('uncertain') or block.get('analysis_only'))


def _previous_group_ids(previous,blocks):
    if not previous:return set()
    src=previous.get('source') or {}
    scene=previous.get('scene') or {}
    ids=set(scene.get('source_paragraph_ids',()))
    before=[b for b in (src.get('draft') or {}).get('blocks',()) if b.get('id') in ids and b.get('kind')=='scene']
    first=next((b for b in blocks.values() if b.get('kind')=='scene'),None)
    if not before or not first or not _confirmed(first) or not _confirmed(before[-1]):return set()
    from .relationship_look_continuity import _positive_time
    if _positive_time([first])!=_positive_time([before[-1]]):return set()
    if not _heading_places(first,blocks) or _heading_places(first,blocks)!=_heading_places(before[-1]):return set()
    if re.search(r'次日|翌日|隔天|多年后|闪回|回忆|later|next day',first.get('text',''),re.I):return set()
    return {p['person_ref'] for p in scene.get('people',()) if p.get('presence_type')=='visible'}


def group_action_index(catalog,sources,previous=None):
    """A unique group of the stated size in the evidenced scene, or an
    immediately continuing group at the same set. No dialogue inference."""
    groups={}
    for owner in catalog:
        if owner.get('asset_type')!='CHARACTER':continue
        fields=definition(owner)
        group=fields.get('group_visual_policy') or {}
        label=fields.get('source_name')
        if not isinstance(group,dict) or not isinstance(label,str) or len(label.strip())<2:continue
        count=group.get('member_count')
        if type(count)!=int or count<2 or len(group.get('members') or ())!=count:continue
        groups.setdefault((label.strip(),count),[]).append(owner)
    if not groups:return []
    blocks=_source_blocks(sources)
    by_scene=source_scene_index(blocks)
    first=next(iter(blocks),None)
    carried=_previous_group_ids(previous,blocks[first]) if first else set()
    rows=[]
    for (name,count),owners in groups.items():
        candidates={}
        for owner in owners:
            for ref in _evidence(owner,blocks):
                if ref in by_scene:
                    candidates.setdefault(by_scene[ref],set()).add(owner['asset_id'])
        # The optional modifier only covers a short descriptive phrase.
        pattern=re.compile(r'(?<![\d一二两三四五六七八九十])([两二三四五六七八九十]|\d{1,2})\s*[名位个](?:[\u4e00-\u9fff]{1,8}的)?'+re.escape(name)+r'(?!之一|中的|其中|甲|乙|丙|丁)')
        for eid,scene_blocks in blocks.items():
            opening=next((pid for pid,b in scene_blocks.items() if b.get('kind')=='scene'),None)
            for pid,block in scene_blocks.items():
                if block.get('kind')!='action' or not _confirmed(block):continue
                anchor=by_scene.get(eid+':'+pid)
                if not anchor or not anchor[1] or not _confirmed(scene_blocks[anchor[1]]):continue
                matches=pattern.findall(block.get('text',''))
                if not matches or not all(_COUNT.get(v,v)==count or v==str(count) for v in matches):continue
                choices=candidates.get(anchor,set())
                if not choices and eid==first and anchor==(eid,opening):
                    choices=carried.intersection(owner['asset_id'] for owner in owners)
                if len(choices)==1:
                    rows.append(dict(episode_id=eid,paragraph_id=pid,person_ref=next(iter(choices)),
                                     source_name=name,member_count=count))
    return rows


def restore_group_actions(relationships,catalog,sources,previous=None,scene_scope=None):
    """Replace only one demonstrably out-of-scope generic extra. Preserve
    dialogue, roster conflicts, look choices, multi-location scenes and edits."""
    hints=group_action_index(catalog,sources,previous)
    if not hints:return []
    people={a['asset_id']:a for a in catalog if a.get('asset_type')=='CHARACTER'}
    looks={}
    for a in catalog:
        if a.get('asset_type')=='LOOK':
            looks.setdefault(a.get('parent_asset_id'),[]).append(a)
    blocks=_source_blocks(sources)
    audit=[]
    for eid,entry in relationships['episodes'].items():
        for scene in entry['scenes']:
            if scene_scope and scene['scene_id'] not in scene_scope.get(eid,()):continue
            ids=scene.get('source_paragraph_ids',())
            targets={h['person_ref']:h for h in hints if h['episode_id']==eid and h['paragraph_id'] in ids}
            if len(targets)!=1 or len(scene.get('location_refs',()))!=1:continue
            aid,hint=next(iter(targets.items()))
            roster=scene.get('people',())
            if any(p.get('person_ref')==aid for p in roster) or len(looks.get(aid,()))!=1:continue
            group_look=looks[aid][0]
            if definition(group_look).get('group_visual_policy')!=definition(people[aid]).get('group_visual_policy'):continue
            stale=[]
            for p in roster:
                old=people.get(p.get('person_ref'))
                if not old or p.get('presence_type')!='visible' or len(p.get('look_refs',()))!=1:continue
                d=definition(old)
                role=d.get('source_name') or ''
                if (not isinstance(role,str) or len(role)<2 or role==hint['source_name']
                        or not hint['source_name'].endswith(role) or d.get('group_visual_policy') or d.get('crowd_reference')):continue
                usage=d.get('usage_rules') or {}
                declared=usage.get('episode_ids') if isinstance(usage,dict) else None
                if (not isinstance(declared,list) or not declared or not old.get('evidence') or _evidence(old,blocks)
                        or not all(isinstance(ep,str) and re.fullmatch(r'EP\d+',ep) and ep>eid for ep in declared)):continue
                if p.get('presence_rule') not in ('','visible',None) or p.get('location_refs')!=scene['location_refs']:continue
                if set(p)-{'person_ref','look_refs','location_refs','presence_rule','presence_type'}:continue
                if not any(a['asset_id'] in p['look_refs'] for a in looks.get(old['asset_id'],())):continue
                # A separate speech turn or distinct actor must never be replaced.
                mentions=[blocks[eid][i] for i in ids if i in blocks[eid]]
                if any(role in str(b.get('speaker') or '') or
                       (b.get('kind')=='action' and re.search(r'(?:另一|另一个|一名|一位|一位新的|其他|新来的)'+re.escape(role),b.get('text','')))
                       for b in mentions):continue
                if any(u.get('target_ref') in (aid,old['asset_id'],role,hint['source_name']) for u in entry.get('unresolved',()) if isinstance(u,dict)):continue
                stale.append(p)
            if len(stale)!=1:continue
            p=stale[0]
            audit.append(dict(kind='source_counted_group',scene_id=scene['scene_id'],original=p['person_ref'],**hint))
            p.update(person_ref=aid,look_refs=[group_look['asset_id']])
    return audit


def frozen_predecessor(engine,project,sources):
    """Only the immediate predecessor at the checked source version is eligible."""
    if not sources:return None
    versions=((project.get('planning_staging') or {}).get('frozen') or {}).get('source_versions') or {}
    if not versions or not hasattr(engine,'catalog_review_sources'):return None
    order=[e.get('id') for e in project.get('episodes',())]
    eid=sources[0]['episode_id']
    if eid not in order or not order.index(eid):return None
    prev=order[order.index(eid)-1]
    if not versions.get(prev):return None
    before=engine.catalog_review_sources(project,[prev])
    if len(before)!=1 or before[0].get('episode_id')!=prev or before[0].get('locked_version')!=versions[prev]:return None
    return before[0]


def preceding_speaker_facts(engine,project,catalog,sources,allowed):
    if not catalog or not allowed:return []
    before=frozen_predecessor(engine,project,sources)
    return adjacent_turns(catalog,before,sources[0],allowed) if before else []


def adjacent_turns(catalog,previous,current,allowed):
    from source_voice_syntax_v4 import block_voice_source, DEVICE_VOICE
    from .source_content import _speaker_catalog_index, _name_key, collective_speech
    prev,eid=previous['episode_id'],current['episode_id']
    blocks=_source_blocks([previous,current])
    if prev==eid or prev not in blocks or eid not in blocks:return []
    def scenes(ep):
        out=[]
        for pid,b in blocks[ep].items():
            if b.get('kind')=='scene':out.append([])
            if out:out[-1].append((pid,b))
        return out
    old,new=scenes(prev),scenes(eid)
    if not old or not new:return []
    left,right=old[-1],new[0]
    def heading(rows):
        row=rows[0][1]
        if not _confirmed(row):return ''
        title=re.sub(r'^\s*\d+\s*[-–—.]\s*\d+\s*','',row.get('text') or '')
        return ''.join(title.split()).casefold()
    if not heading(left) or heading(left)!=heading(right):return []
    if len(_heading_places(right[0][1],blocks[eid]))!=1:return []
    changed=re.compile(r'次日|翌日|隔天|天后|年后|小时后|闪回|回忆|换班|新任|新上任|接替|接任|换了人|另换|顶班|交班|新来的|next day|later|flashback|shift change|newly appointed',re.I)
    if any(changed.search(b.get('text') or '') for _,b in right if b.get('kind') in ('action','scene','context','cast')):return []
    collective=collective_speech(catalog,blocks)
    def turns(ep,scene):
        return [(pid,b.get('speaker'),block_voice_source(b)) for pid,b in scene
                if b.get('kind')=='dialogue' and _confirmed(b) and b.get('speaker') and block_voice_source(b)!=DEVICE_VOICE
                and ep+':'+pid not in collective]
    earlier,later=turns(prev,left),turns(eid,right)
    shared={name for _,name,_ in earlier}&{name for _,name,_ in later}
    if len(shared)<2:return []
    index=_speaker_catalog_index(catalog,blocks)
    facts=[]
    for pid,label,voice in later:
        if label not in shared:continue
        if any(re.search(re.escape(label)+r'[^。！？；]{0,12}(?:死去|阵亡|身亡|换班|离职)',b.get('text','')) for _,b in left if b.get('kind')=='action'):continue
        different=re.compile(r'(?:另(?:一)?[位名个]?|第二[位个名]|接班|代班|接手|换来|换成|新来的|顶替)'
                             r'[^，,。；！：、\n]{0,8}'+re.escape(label))
        if any(different.search(b.get('text') or '') for _,b in right if b.get('kind') in ('action','context','cast')):continue
        names=index.names.get(_name_key(label),())
        if len(names)!=1 or names[0] not in allowed:continue
        owner=names[0]
        from source_voice_syntax_v4 import OFF_CAMERA_PERSON
        if owner in index.voice_only and voice!=OFF_CAMERA_PERSON:continue
        evidence=index.evidence[owner]
        refs=[prev+':'+p for p,n,v in earlier if n==label and v==voice and prev+':'+p in evidence]
        if not refs:continue
        facts.append(dict(source_name=label,person_ref=owner,previous_ref=refs[-1],source_ref=eid+':'+pid))
    return facts


def retain_preceding_turns(engine,project,prior,merged,sources,request):
    """Restore the same verified continuation used by the original request."""
    from .source_content import _speaker_catalog_index, _name_key
    if not sources or not prior:return []
    allowed=request['payload'].get('writable_existing_asset_ids') or []
    blocks=_source_blocks(sources)
    index=_speaker_catalog_index(merged,blocks)
    from .catalog_scope_evidence import contextual_role
    by_id={a['asset_id']:a for a in merged}
    audit=[]
    def strictly_later(other,eid):
        # The inherited turn is always in scene one. A second identity may
        # first speak in a later scene of the same episode.
        start=index.first_seen.get(other,0)
        if start<int(eid[2:]) or any(ep<eid for ep in index.scope[other]):return False
        if start>int(eid[2:]) and eid not in index.scope[other]:return True
        anchors=[r for r in index.evidence[other] if r.startswith(eid+':')]
        return bool(anchors) and all(index.scenes.get(r,(None,None))[1] for r in anchors)
    for fact in preceding_speaker_facts(engine,project,prior,sources,allowed):
        aid,ref=fact['person_ref'],fact['source_ref']
        eid=ref.split(':',1)[0]
        candidates=index.names.get(_name_key(fact['source_name']),())
        if aid not in candidates or any(ref in index.evidence[a] for a in candidates):continue
        if len(candidates)==1 and not contextual_role(fact['source_name']):continue
        # Never let a previous scene overrule a conflicting explicit same-scene anchor.
        if any(any(index.scenes.get(r)==index.scenes.get(ref) for r in index.evidence[a])
               for a in candidates if a!=aid):continue
        # Every competing identity must first be evidenced strictly later.
        if not re.fullmatch(r'EP\d+',eid):continue
        if any(not strictly_later(a,eid) for a in candidates if a!=aid):continue
        actor=by_id[aid]
        actor['evidence']=list(dict.fromkeys([*(actor.get('evidence') or []),ref]))
        details=definition(actor)
        usage=details.get('usage_rules') or {}
        episodes=list(usage.get('episode_ids') or ())
        actor['definition']={**details,'usage_rules':{**usage,'episode_ids':episodes}}
        if eid not in episodes:episodes.append(eid)
        audit.append(dict(code='continued_speaker_from_previous_scene',**fact))
    return audit


def qualified_speaker_facts(catalog,sources):
    """Direct a repeated role label to a specific original name, when
    unambiguous in the preceding action. Do not infer who speaks on screen."""
    from .catalog_scope_evidence import _person_names
    from .missing_look import _name_key
    from source_voice_syntax_v4 import block_voice_source, DEVICE_VOICE
    by_name={}
    for actor in catalog:
        if actor.get('asset_type')!='CHARACTER':continue
        d=definition(actor)
        if d.get('group_visual_policy') or d.get('crowd_reference'):continue
        for name in _person_names(actor):
            by_name.setdefault(name,{})[actor['asset_id']]=actor.get('name') or ''
    facts=[]
    for src in sources:
        ep=src['episode_id']
        actions=[]
        for b in (src.get('draft') or {}).get('blocks') or ():
            if b.get('kind')=='scene':actions=[]
            if not _confirmed(b):continue
            if b.get('kind')=='action' and b.get('text') and b.get('id'):actions.append(b)
            if b.get('kind')!='dialogue' or not b.get('id') or not actions or block_voice_source(b)==DEVICE_VOICE:continue
            label=b.get('speaker') or ''
            key=_name_key(label)
            candidates=by_name.get(key,{})
            if len(candidates)<2 or len(key)<2:continue
            # A simple title repeated after two distinct introductions is
            # unresolved. Do not pick the most recent or the first roster row.
            hits={}
            for aid,name in candidates.items():
                if (not isinstance(name,str) or not name.endswith(key) or name==key or len(name)>len(key)+5
                      or not re.fullmatch(r'(?:新任|现任|原任|前任|代理|新上任|候补|临时)'+re.escape(key),name)):continue
                for action in actions:
                    if (re.search(r'(?:^|[▲△，。；！？：\s]|[正是由到向着的])'+re.escape(name),action['text'])
                            and not re.search(r'[“「《][^”」》]*'+re.escape(name),action['text'])):
                        hits[aid]=action['id']
            if len(hits)!=1:continue
            aid,ref=next(iter(hits.items()))
            if any(n!=candidates[aid] and n!=key and n in a['text'] for n in candidates.values() if n for a in actions):continue
            if any(re.search(r'(?:另一名|另一位|前任|原任|原)'+re.escape(key),a['text'])
                   and candidates[aid] not in a['text'] for a in actions):continue
            facts.append(dict(person_ref=aid,source_name=label,source_ref=ep+':'+b['id'],
                              action_ref=ep+':'+ref,qualified_name=candidates[aid]))
    return facts


def attach_speaker_context(request,catalog,sources):
    facts=qualified_speaker_facts(catalog,sources)
    if not facts:return
    request['payload']['source_identity_hints']=facts
    request['system']+=('source_identity_hints列出本场动作中明示全称、对白中使用简称的原文对应。'
                        '按段落核对具体身份，保留对白原字；不要把后来接任者与前任合并。')


def offscreen_namesake_facts(catalog,sources):
    """Only a qualified off-camera cast entry with no competing visual
    evidence can rule out a later visual namesake. Never suppress its voice."""
    from .source_content import _speaker_catalog_index, _scoped_speaker_options
    from .missing_look import _name_key
    from source_voice_syntax_v4 import block_voice_source, OFF_CAMERA_PERSON
    if not sources or not any(a.get('asset_type')=='CHARACTER' and
                              definition(a).get('visual_reference_required') is False for a in catalog):return []
    blocks=_source_blocks(sources)
    index=_speaker_catalog_index(catalog,blocks)
    out=[]
    for eid,rows in blocks.items():
        if not re.fullmatch(r'EP\d+',eid):continue
        scenes=[]
        for pid,b in rows.items():
            if b.get('kind')=='scene':scenes.append([])
            if scenes:scenes[-1].append((pid,b))
        for scene in scenes:
            if any(not _confirmed(b) and b.get('kind') not in ('blank','episode') for _,b in scene):continue
            for pid,b in scene:
                if b.get('kind')!='dialogue' or block_voice_source(b)!=OFF_CAMERA_PERSON:continue
                label=b.get('speaker') or ''
                name=_name_key(label)
                candidates=index.names.get(name,())
                if len(candidates)<2 or len(name)<2:continue
                ids=_scoped_speaker_options(index,label,eid,pid)
                if len(ids)!=1 or ids[0] not in index.source_voices:continue
                late=[aid for aid in candidates if aid not in index.voice_only and index.first_seen.get(aid,0)>int(eid[2:])
                      and not any(ep<=eid for ep in index.scope[aid])]
                if not late:continue
                cast=[item.strip() for _,row in scene if row.get('kind')=='context'
                      for item in re.split(r'[:：、,，]',row.get('text','')) if _name_key(item)==name]
                if not cast or not all(re.search(r'[（(]\s*(?:画外音?|电话声|电话音|电话|VO|V\.O\.)\s*[）)]',item,re.I) for item in cast):continue
                visual=False
                for _,row in scene:
                    if row.get('kind')=='dialogue' and _name_key(row.get('speaker'))==name and block_voice_source(row)!=OFF_CAMERA_PERSON:
                        visual=True
                    if row.get('kind')!='action':continue
                    text=row.get('text','').casefold()
                    # An incoming text or a contact being dialled is not
                    # the sender standing in front of the camera.
                    if (name in text and re.search(re.escape(name)+r'(?!(?:的)?(?:号码|来电|发来的(?:加急)?短信|发来的消息))',text)):
                        visual=True
                if not visual:
                    out.append(dict(source_ref=eid+':'+pid,voice_ref=ids[0],excluded_visual_refs=sorted(late)))
    return out


def apply_offscreen_namesakes(relationships,catalog,sources,scene_scope):
    facts=offscreen_namesake_facts(catalog,sources)
    audit=[]
    for fact in facts:
        eid,pid=fact['source_ref'].split(':',1)
        for scene in relationships['episodes'].get(eid,{}).get('scenes',()):
            if scene_scope and scene['scene_id'] not in scene_scope.get(eid,()):continue
            if pid not in scene.get('source_paragraph_ids',()):continue
            protected={aid for row in scene.get('catalog_review_bindings',()) for aid in row.get('asset_ids',())}
            for actor in list(scene.get('people',())):
                ref=actor['person_ref']
                if (ref not in fact['excluded_visual_refs'] or ref in protected or actor.get('presence_type')!='visible'
                        or actor.get('presence_rule') not in (None,'','visible')
                        or set(actor)-{'person_ref','look_refs','presence_type','presence_rule','location_refs'}):continue
                scene['people'].remove(actor)
                audit.append(dict(kind='offscreen_namesake_only',scene_id=scene['scene_id'],removed=ref,**fact))
    return audit
