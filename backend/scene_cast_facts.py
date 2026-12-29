"""Join confirmed scene facts at first publication, across batch boundaries.

Never edit a submitted project, an ambiguous choice, or a source line.  Project
only a single owned LOOK.  No asset is created by this pass.
"""
import re
from collections import defaultdict

from .catalog_scope_evidence import _person_names
from .missing_look import _source_blocks, definition
from .outfit_policy import special
from .presence import presence_type
from .relationship_look_continuity import (_actions, _positive_time, _same_episode_order,
    _WARDROBE_SWITCH, _FORM, _wardrobe_change, _ESTATE)

# An editorial flashback marker is not a change of clothes on the resumed timeline.
_CUT=re.compile(r'次日|翌日|另一天|次晨|隔天|多日后|几年后|(?:天|个月|年|小时)后|next day|days? later',re.I)
_BODY=re.compile(r'半裸着?上身|(?:裸露|赤裸)(?:着|的)?上身|上身(?:赤裸|裸露)')
_SUIT=re.compile(r'黑色?(?:定制)?(?:三件套)?西装(?!裤|领带|保镖)')
_MOVE=re.compile(r'跟上.{0,6}离开|跟上[^，。\n]{2,10}[。！]|携.{1,6}离开|挽.{1,6}走|牵.{1,8}离开|跟随.{1,6}离开|跟了出去|一同走|跟着.{1,6}走')
_LAYER=re.compile(r'脱(?:下来|下|掉|去|了)|解下|摘下|\b(?:takes? off|took off|removes?|removed)\b',re.I)
_GARMENT=re.compile(r'大衣|外套|披风|风衣|夹克|披肩|上衣|围巾|\b(?:overcoat|coat|jacket|cloak|scarf|shawl)\b',re.I)
_DRAPE=re.compile(r'披(?:在|给|到|上)|裹住|盖在|搭在|\b(?:drapes?|puts?|places?|wraps?)\b.{0,30}?\b(?:over|around|on)\b',re.I)
_REPLACE=re.compile(r'穿回|穿上|披回|披上|脱下|脱掉|取下|解下|还给|拿回|换下|交还|摘下|披到|递给|\b(?:puts? .*back on|hands? .*back|returns? (?:the|his|her)|removes?|takes? off)\b',re.I)
_REENTER=re.compile(r'重新(?:进|走进|冲进|进入|返回)|再(?:次)?(?:走|冲)?进|又(?:走|冲|闯|跑)?了?进|折返|返回')
_EXIT_PAIR=re.compile(r'(?:把|将)?(?:两个人|两人|二人|他们|她们)(?:一起|一同)?(?:拖|带|拉|推|赶|架)出[^，。！？；\n]{0,10}')
_SHARED_RETURN=re.compile(r'(?:跟随|随|跟着|同|与).{1,10}(?:重新进|再次进|又冲|又进|折返|返回)')
_COLOR_DRESS=re.compile(r'(?:金银|银|金|红|黑|白|粉|蓝|紫)色(?:亮片|挂脖|露背|抹胸)?(?:晚)?礼服')


def _owned_action(actor, names, source, pattern):
    for sentence in source:
        for clause in re.split(r'[。！？；\n]',sentence):
            for found in pattern.finditer(clause):
                prefix=clause[:found.start()]
                matches=[(prefix.rfind(name),pid) for pid,items in names.items() for name in items
                         if len(name)>1 and name in prefix]
                if matches:
                    pos=max(x for x,_ in matches)
                    if {who for x,who in matches if x==pos}=={actor}:
                        end=max(pos+len(name) for name in names[actor] if prefix.startswith(name,pos))
                        if re.fullmatch(r'\s*(?:(?:穿着?|身穿|一身|仍穿着?|的|身上的|正|仍然)|(?:靠|跪|坐|躺|站)(?:在|着)[^，,]{1,8}[，,])?\s*',prefix[end:]):
                            return True
                suffix=clause[found.end():]
                if re.search(r'穿着?$|身穿$',prefix) and any(suffix.startswith('的'+name) and
                        sum(name in aliases for aliases in names.values())==1 for name in names.get(actor,())):
                    return True
    return False


def _self_conflict(person,alias,source):
    """Discard only an impossible self-passive note with a matching source action."""
    note=person.get('presence_rule') or ''
    for name in sorted(alias,key=len,reverse=True):
        if len(name)<2 or '被'+name not in note:continue
        for part in re.split(r'[；;]',note):
            found=re.search('被'+re.escape(name)+r'([\u4e00-\u9fff]{2,4})(?:[，。]|$)',part)
            if not found:continue
            originals=[line.lstrip('△▲※ ').strip() for line in source if
                       line.lstrip('△▲※ ').startswith(name) and found[1] in line and '被'+name not in line]
            if len(originals)==1:
                person['presence_rule']=note.replace(part,originals[0].rstrip('。'),1)
                return True
    return False


def _participant(text,names,*,first=False):
    # Only resolve a uniquely named participant. Do not infer pronouns.
    text=text.casefold()
    hits=[]
    for who,aliases in names.items():
        for word in aliases:
            if len(word)<2:continue
            for m in re.finditer(re.escape(word),text):
                if word.isascii() and ((m.start() and text[m.start()-1].isalpha()) or
                    (m.end()<len(text) and text[m.end()].isalpha())):continue
                hits.append((m.start(),m.end(),who))
    if not hits:return None
    pos=min(x[0] for x in hits) if first else max(x[1] for x in hits)
    best=[h for h in hits if h[0 if first else 1]==pos]
    longest=max(end-start for start,end,_ in best)
    ids={who for start,end,who in best if end-start==longest}
    return next(iter(ids)) if len(ids)==1 else None


def _layers(lines,names):
    result={}
    for part in re.split(r'[。！？；\n]|(?<=\w)\.(?=\s|$)','\n'.join(lines)):
        for action in _LAYER.finditer(part):
            prefix=part[:action.start()]
            if re.search(r'没有|并未|不要|想要|不能|准备|正要|让|帮|替|打算|差点|\b(?:not|never|about to|helps?)\b',prefix[-16:],re.I):continue
            owner=_participant(prefix,names)
            item=_GARMENT.search(part,action.end(),action.end()+26)
            if not owner or not item:continue
            between=part[action.end():item.start()]
            if re.search(r'[，,]|对方|别人|他的|她的',between) or _participant(between,names):continue
            garment=item[0]
            result[owner]=(garment,'off')
            drape=_DRAPE.search(part,item.end())
            if not drape:continue
            target=_participant(re.split('[，,]',part[drape.end():])[0][:36],names,first=True)
            if target and target!=owner:result[target]=(garment,'on')
    return result


def _limit_return(person,actor,names,lines):
    """A shared exit does not imply a shared return. Keep the first action."""
    note=person.get('presence_rule') or ''
    if not _SHARED_RETURN.search(note):return False
    text='\n'.join(lines)
    exit_pair=_EXIT_PAIR.search(text)
    if not exit_pair:return False
    after=text[exit_pair.end():]
    if any(len(n)>1 and n in after.casefold() for n in names[actor]):return False
    other=_participant(note,names)
    if not other or other==actor:return False
    for line in re.split('[。！？；\n]',after):
        m=_REENTER.search(line)
        if m and not re.search('两人|二人|一起|一同|他们|她们',line) and _participant(line[:m.start()],names)==other:
            if not any(len(n)>1 and n in line.casefold() for i,ns in names.items() if i!=other and i!=actor for n in ns):
                partner=max((n for n in names[other] if n in note),key=len,default='另一人')
                departure='开场与'+partner+'一同被'+re.sub(r'^(?:把|将)?(?:两个人|两人|二人|他们|她们)(?:一起|一同)?','',exit_pair[0])+'，离场后不再入镜'
                person['presence_rule']='；'.join(departure if _SHARED_RETURN.search(part) else part
                                                 for part in re.split('[；;]',note)).rstrip('。')+'。'
                return True
    return False


def consolidate_revealed_roles(relationships, assets, blocks):
    """Resolve a provisional role only within the scene that owns its evidence.

    Require a unique named actor, explicit identity reuse in the catalogue,
    and an independent reveal in an attributed action. A generic name alone,
    a line of dialogue or the reuse of a costume proves none of these.
    """
    names=defaultdict(list)
    for ref,asset in assets.items():
        if asset.get('asset_type')=='CHARACTER' and asset.get('name'):
            names[asset['name']].append(ref)
    redirects={}
    for alias,ids in names.items():
        if len(ids)!=1:
            continue
        ref=ids[0]
        actor=assets[ref]
        info=definition(actor)
        description=str(info.get('description') or '')
        if (not re.search('沿用|使用|复用',description)
                or re.search('不(?:再|应|要|能|得|宜)?(?:沿用|使用|复用)|禁止|不是|并非|未确认|尚未|不确定',description)):
            continue
        targets=[key for name,choices in names.items() if len(choices)==1 and name!=alias
                 and re.search(r'(?:沿用|使用|复用)'+re.escape(name)+r'(?:的)?身份',description)
                 for key in choices]
        if len(targets)!=1:
            continue
        target=targets[0]
        other=definition(assets[target])
        if (not info.get('visual_form') or info['visual_form']!=other.get('visual_form')
                or any(d.get('members') or d.get('group_visual_policy') for d in (info,other))):
            continue
        name=assets[target]['name']
        reveal=re.compile(re.escape(alias)+r'\s*(?:——|—|原来是|就是|正是)\s*'+re.escape(name)+r'(?![A-Za-z0-9])')
        anchors=set()
        confirmed=set()
        for evidence in actor.get('evidence') or ():
            if not isinstance(evidence,str) or ':' not in evidence:continue
            eid,pid=evidence.split(':',1)
            block=blocks.get(eid,{}).get(pid) or {}
            if block.get('kind')!='action' or block.get('uncertain') or block.get('analysis_only'):continue
            text=block.get('text') or ''
            if alias in text:anchors.add((eid,pid))
            if reveal.search(text) and not re.search('不是|并非|疑似|以为|看似|误以为|仿佛|假扮|冒充|[?？]',text):
                confirmed.add(evidence)
        if confirmed and anchors:
            redirects[ref]=(target,alias,anchors,sorted(confirmed))
    audit=[]
    if not redirects:return audit
    for eid,ep in relationships['episodes'].items():
        for scene in ep.get('scenes',()):
            if ep.get('unresolved'):continue
            rows=scene.get('people',[])
            roster={row['person_ref']:row for row in rows}
            if len(roster)!=len(rows):continue
            source=set(scene.get('source_paragraph_ids',()))
            for row in rows[:]:
                ref=row['person_ref']
                if ref not in redirects:continue
                target,alias,anchors,reveal=redirects[ref]
                owner=roster.get(target)
                if (not owner or owner not in rows or target in redirects
                        or row.get('presence_rule') not in ('visible','',None)
                        or not any((eid,pid) in anchors for pid in source)
                        or any(presence_type(r)!='visible' or len(r.get('look_refs') or [])!=1 for r in (row,owner))
                        or not owner.get('location_refs') or set(row.get('location_refs') or [])!=set(owner['location_refs'])):
                    continue
                # A second speaking role or an earlier unrelated reveal is not evidence of a duplicate.
                if not any((eid,min(source)) <= tuple(key.split(':',1)) for key in reveal):continue
                decisions=scene.get('catalog_review_bindings') or []
                if any(target in b.get('asset_ids',[]) for b in decisions):continue
                if any((blocks.get(eid,{}).get(pid) or {}).get('speaker')==assets[target]['name'] for pid in source):continue
                match=[b for b in decisions if ref in b.get('asset_ids',[])]
                if not match or any(b.get('resolution')!='visual_person' or b['asset_ids']!=[ref]
                                    or b.get('source_name')!=alias or not b.get('source_paragraph_ids') for b in match):
                    continue
                speech=[blocks.get(eid,{}).get(pid,{}) for b in match for pid in b['source_paragraph_ids']]
                if any(u.get('kind')!='dialogue' or u.get('speaker')!=alias or u.get('uncertain')
                       or u.get('analysis_only') or u.get('id') not in source for u in speech):continue
                for b in match:b['asset_ids']=[target]
                rows.remove(row)
                audit.append(dict(episode_id=eid,scene_id=scene['scene_id'],reason='confirmed_role_reveal',
                                  from_ref=ref,person_ref=target,source_refs=reveal,
                                  source_paragraph_ids=[u['id'] for u in speech]))
    return audit


def reconcile(plan, sources):
    assets={a['asset_id']:a for a in plan['assets']}
    names={i:_person_names(a) for i,a in assets.items() if a.get('asset_type')=='CHARACTER'}
    choices=defaultdict(dict)
    for ref,a in assets.items():
        if a.get('asset_type')!='LOOK' or a.get('parent_asset_id') not in names:continue
        data=definition(a)
        if data.get('crowd_reference') or data.get('group_visual_policy'):continue
        choices[a['parent_asset_id']][ref]=' '.join(str(v or '') for v in
            (a.get('name'),data.get('wardrobe_base'),data.get('description')))
    blocks=_source_blocks(sources)
    evidence=consolidate_revealed_roles(plan['relationships'],assets,blocks)
    prior={};saved={};count=0
    for eid,entry in sorted(plan['relationships']['episodes'].items()):
        for sc in entry.get('scenes',()):
            sid=sc.get('scene_id')
            rows=[blocks.get(eid,{}).get(pid,{}) for pid in sc.get('source_paragraph_ids',())]
            lines=[row.get('text','') for row in _actions(rows)]
            text='\n'.join(lines)
            stamp=_positive_time(rows)
            present=sc.get('time_layer')=='PRESENT'
            if present:count+=1
            places=set(sc.get('location_refs',()))
            participants={a['person_ref']:a for a in sc['people'] if presence_type(a)=='visible'}
            cast={who:names[who] for who in participants if who in names}
            layers=_layers(lines,cast) if present and _LAYER.search(text) else {}
            back=saved.get(sc.get('return_to'),{})
            for actor,person in participants.items():
                original=person.get('look_refs') or []
                if actor not in names or len(original)!=1 or original[0] not in choices[actor]:continue
                if _limit_return(person,actor,cast,lines):
                    evidence.append(dict(scene_id=sid,person_ref=actor,reason='separate_return'))
                if _self_conflict(person,names[actor],lines):
                    evidence.append(dict(scene_id=sid,person_ref=actor,reason='source_actor_reinstated'))
                ref=original[0];new=ref;why=None
                other=[names[x] for x in participants if x!=actor and x in names]
                change=any(_wardrobe_change(text,names[actor],other,p) for p in (_WARDROBE_SWITCH,_FORM))
                fixed=any(ref in fact.get('asset_ids',()) for fact in sc.get('catalog_review_bindings') or ())
                action_proof=any(eid+':'+str(row.get('id')) in (assets[ref].get('evidence') or [])
                                 for row in rows if row.get('kind')=='action')
                explicit=False
                for cue in (_BODY,_SUIT):
                    if not cue.search(text) or not _owned_action(actor,names,lines,cue):continue
                    explicit=True
                    matched=[k for k,v in choices[actor].items() if cue.search(v)]
                    if len(matched)==1 and not fixed and not change:
                        new=matched[0];why='on_body_source'
                    break
                previous=prior.get(actor)
                if present and not fixed and not change and not explicit and not _CUT.search(text):
                    if actor in back and back[actor]['places']&places:
                        previous=back[actor]
                    if previous and _same_episode_order(previous['ep'],eid) and count-previous['pos']<=3:
                        old=previous['ref']
                        shared=bool(previous['places']&places)
                        same_time=not(stamp and previous['stamp'] and stamp!=previous['stamp'])
                        stable=any(a!=actor and previous['others'].get(a)==p.get('look_refs')
                                   and len(p.get('look_refs') or [])==1
                                   and special(assets.get(p['look_refs'][0],{}))
                                   for a,p in participants.items())
                        # E.g. the same exhibition, still showing the other lead in the same event LOOK.
                        cross=stable and previous['active'] and re.search(r'台上|登台|展演|走上台|展览|走秀|婚礼|典礼',text)
                        returning=actor in back and back[actor] is previous and shared
                        estate=_ESTATE.match(sc.get('place') or '')
                        moving=(estate and previous['place'].startswith(estate[1]) and previous['departed']
                                and count==previous['pos']+1 and len(participants.keys() & previous['others'].keys())>=2)
                        # A daily outfit is just as continuous as an event outfit.
                        # A special design belonging to another episode is not evidence of a switch.
                        daily_chain=(shared and stamp and previous['stamp']==stamp and count-previous['pos']<=2
                                     and previous['place']==sc.get('place') and special(assets[ref])
                                     and not special(assets[old]))
                        if ((returning or daily_chain or ((shared or moving) and previous['active'] and (same_time or cross)))
                                and old!=ref and not (action_proof and special(assets[ref])) and not
                                _wardrobe_change(text,names[actor],other,re.compile(r'穿着|身穿|换好|换穿|一身|穿上|脱去|换了|改穿'))):
                            new=old;why='return_to_costume' if returning else 'same_event_costume'
                if new!=ref:
                    evidence.append(dict(scene_id=sid,person_ref=actor,original_look_refs=[ref],look_refs=[new],reason=why))
                    person['look_refs']=[new]
                    # A free-text event inference must not keep naming the retired dress.
                    old_name=assets[ref].get('name') or ''
                    note=person.get('presence_rule') or ''
                    for match in _COLOR_DRESS.findall(old_name):
                        if match in note and match not in text:
                            note=note.replace(match,'本场延续的礼服')
                    if special(assets[new]):
                        note=re.sub(r'沿用(?:此前|本场|原有|当下|之前)?(?:主线)?日常装','延续原场造型',note)
                    person['presence_rule']=note
                if present:
                    layer=layers.get(actor)
                    if (not layer and previous and previous.get('layer') and previous['ref']==new
                            and previous['places']&places and (not stamp or previous['stamp'] in (stamp,None))
                            and _same_episode_order(previous['ep'],eid) and count-previous['pos']<=3
                            and not change and not _CUT.search(text)
                            and not _wardrobe_change('\n'.join(line for line in lines if _GARMENT.search(line)),names[actor],other,_REPLACE,keep_layers=True)):
                        layer=previous['layer']
                        garment,mode=layer
                        note=person.get('presence_rule') or ''
                        state=('延续已脱下'+garment+'的状态，保留原内搭' if mode=='off'
                               else '延续肩上披着'+garment+'的状态，保留原造型')
                        if state not in note and not (mode=='off' and garment in note and
                                re.search(r'脱下|已脱|未披回|未穿回|交出',note)):
                            person['presence_rule']=(note.rstrip('。')+'。' if note else '')+state+'。'
                            evidence.append(dict(scene_id=sid,person_ref=actor,reason='layer_'+mode))
                    active=bool(explicit or special(assets[new]) or (previous and new==previous['ref']
                        and previous['active'] and previous['places']&places and _same_episode_order(previous['ep'],eid)))
                    prior[actor]=dict(ep=eid,ref=new,active=active,stamp=stamp or (previous['stamp'] if previous and previous['places']&places else None),places=places,pos=count,layer=layer,
                        place=sc.get('place') or '',departed=bool(_MOVE.search(text)),others={k:a.get('look_refs') for k,a in participants.items()})
            if present:saved[sid]={k:prior[k] for k in participants if k in prior and prior[k]['pos']==count}
    return evidence
