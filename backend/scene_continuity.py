"""Resolve evidence at scene merge, not from a LOOK number or an arbitrary word in speech."""
import re

from .presence import presence_type

# These clauses introduce a physical space inside a recalled event. "He said
# the room was empty", "looking toward ..." and scene returns do not qualify.
_RECALL = re.compile(
    r'^(?:[▲△◆※\s【（\[])*(?:[^，。；：:「“”」！？]{0,18}?(?:记忆中|回忆中|回忆里|记忆里|闪回(?:画面)?)[】）\]]?\s*[，,：:、\s]+)'
    r'([^，。；：:「“”」！？]{2,24}?)(?:里|内|中|上|外)(?=[，,。；：:\s])')
_CHANGE = re.compile(r'换好|换上|改穿|换回|穿回|更衣完|换完|换了(?:一|身|套)|(?:换衣间|更衣室|试衣间).{0,24}(?:仅穿|换|穿着|一身)|'
                     r'\b(?:changes? (?:back )?into|emerges? (?:wearing|dressed in))\b',re.I)
_NEG = re.compile(r'打算|尚未|并未|准备|还没|想要|即将|将要|让她|让他|帮她|帮他|试图|计划|要去|并不|不愿|不肯|等她|等他|(?:about to|plans? to|has not)\b',re.I)
_RESET = re.compile(r'次日|另一天|隔天|翌日|第二天|第二日|转天|天亮后|(?:天|年|小时|月|周)后|\b(?:next (?:morning|day)|days? later|later that)\b',re.I)
_PREP = re.compile(r'(?:摸|碰|手指划过|取|捧|拿|抱|看|挂|拎|提|摆弄|抚过|挑选|整理).{0,14}(?:礼服|裙子|婚纱|衣架|西服|西装|戏服|制服|服装)')
_DRESSED = re.compile(r'(?:已穿|披着|穿着|身穿|一身|身着|换好|换上|套上|身披|改穿|穿回|穿上|脱下|脱掉)')
_ANCHOR = re.compile(r'(?:承接|接续|延续|继续|紧接|沿用|仍穿|仍然穿|上一(?:场|幕|集))')
# Structured cue is carried in the existing presence_rule field. Both
# lengths match historical paragraph formats and no new schema is needed.
_SWITCH = re.compile(r'换装界点\[(P[0-9]+)\]')

def _on_screen(scene):
    return {a['person_ref']:a for a in scene.get('people',()) if a.get('person_ref')
            and presence_type(a)=='visible'}

def _person_action(text, names, roster):
    """Match the subject of a wardrobe verb, not a viewer or its object."""
    text=text.casefold()
    for clause in re.split('[。！；！？]',text):
        if _NEG.search(clause):continue
        mentions=[(clause.rfind(name.casefold()),len(name),name.casefold()) for name in names if len(name)>1]
        pos,_,name=max(mentions,default=(-1,0,''))
        if pos<0:continue
        tail=clause[pos+len(name):]
        if any(n.casefold() in tail for n in roster if len(n)>1):continue
        if re.match(r'^(?:已经|已|正|此时|她|他|身上|这时|则|也|只|刚|终于|还|仍然|仍|又|早已|\s|走出|走出来|从[^，。]{0,10}走出|一转身|[，,、]){0,5}'
                    r'(?:换|穿|仅穿|一身|更衣|改穿|身着|身穿|只穿|摸|抚|手指|取|捧|拎|提|拿|抱|轻抚|轻摸|挑选|changes? |emerges? )',tail):
            yield clause

_CLOTHING = re.compile(r'(?:衣|服|装|裙|袍|裤|衫|褂|婚纱|礼裙|背心|马甲|大氅|夹克|斗篷|披风|皮草|校服|西服|睡袍|睡裙|旗袍|汉服|西装|浴巾|泳装|更衣|穿着|身穿|仅穿|只穿|换了身|换了一身|换上一身|'
                        r'\b(?:suit|dress|outfit|gown|uniform|robe|clothes|clothing|pants|jacket|shirt|tuxedo|pyjamas|pajamas)\b)',re.I)

def _outfit_change(line):
    # Changing a phone, position, subject, facial expression, etc. is not a LOOK.
    return any(_CLOTHING.search(line[hit.start():hit.end()+22].split('，')[0].split(',')[0])
               for hit in _CHANGE.finditer(line))

def _text(rows):
    return '\n'.join(str(r.get('text') or '') for r in rows if r.get('kind') in ('action','narration','scene') and not r.get('analysis_only'))

def _exits(entry):
    return entry.get('look_refs') or []

def _note(changes,eid,scene,who,refs,reason,note):
    entry=_on_screen(scene)[who]
    old=_exits(entry)
    if old==refs and (not note or note in (entry.get('presence_rule') or '')):return
    entry['look_refs']=list(refs)
    if note:
        rule=str(entry.get('presence_rule') or '').strip()
        entry['presence_rule']=(rule.rstrip('。；')+'。' if rule else '')+note
    changes.append(dict(episode_id=eid,scene_id=scene['scene_id'],person_ref=who,
                        original_look_refs=old,look_refs=list(refs),reason=reason))

_TRANSITION = re.compile(r'^[▲△◆※\s【（\[]*(?:闪回|回忆)(?:开始|结束|切入|切出)?[。！】）\]\s]*$')

def _neutral_corridor(space,previous,options,assets):
    # A passage with no specified door or floor can borrow the matching
    # building's plain corridor only. Avoid all room/exit-specific angles.
    if space not in ('走廊','过道','长廊'):return []
    estate=re.match(r'^(.{1,24}?(?:庄园|公馆|别墅|酒店|大厦|老宅|医院|大楼|城堡|王宫))',previous or '')
    if not estate:return []
    answer=[]
    for key in options:
        item=assets[key]
        d=item.get('definition') or {}
        name=d.get('source_name') or item.get('name') or ''
        if not name.startswith(estate[1]) or not name.endswith(space):continue
        if d.get('source_space_mode')!='内' or d.get('entity_kind')!='INTERIOR_CORRIDOR':continue
        if re.search(r'门|卧|房|书斋|病区|手术|电梯|楼梯|出口|室外|室旁|庭院|会议室|餐厅|大堂',name+str(d.get('description') or '')):continue
        answer.append(key)
    return answer

def _recall(eid,scene,rows,assets,changes):
    if scene.get('time_layer')!='FLASHBACK' or len(scene.get('location_refs') or [])!=1:return
    if scene.get('location_evidence') or any(r.get('kind')=='scene' for r in rows):return
    actions=[r for r in rows if r.get('kind') in ('action','narration') and not r.get('analysis_only')]
    actions=[r for r in actions if not _TRANSITION.fullmatch(str(r.get('text') or ''))]
    matches=[(r,m[1]) for r in actions if (m:=_RECALL.match(str(r.get('text') or '')))]
    if len(matches)!=1 or len(actions)!=1:return
    row,space=matches[0]
    if re.search(r'看向|提到|听到|想起|转向|指向|望着|窗外|走向|门外|对面|前往|背对|经过|路过',space):return
    old=scene['location_refs'][0]
    candidates={}
    for ref,asset in assets.items():
        if asset.get('asset_type')!='LOCATION':continue
        definition=asset.get('definition') or {}
        if not isinstance(definition,dict):continue
        keys={asset.get('name') or '',definition.get('source_name') or ''}
        keys.update(a for a in definition.get('aliases') or [] if isinstance(a,str))
        if ref==old and any(space in name for name in keys):return
        if space in keys:candidates[ref]=2
        elif len(space)>1 and any(name.endswith(space) for name in keys):candidates[ref]=1
    best=[ref for ref,v in candidates.items() if v==max(candidates.values())]
    # Several distinct corridors are not interchangeable. Select only if
    # the script or the catalog uniquely identifies the space.
    neutral=False
    if best and candidates[best[0]]==1:
        best=_neutral_corridor(space,(assets.get(old) or {}).get('name'),best,assets)
        neutral=True
    if len(best)!=1 or best[0]==old:return
    new=best[0]
    if any(set(a.get('location_refs') or [])-{old} for a in scene.get('people',())):return
    former=scene.get('place')
    scene.update(place=space,location_refs=[new])
    for person in scene.get('people',()):
        if person.get('location_refs')==[old]:person['location_refs']=[new]
        if former and len(former)>1 and isinstance(person.get('presence_rule'),str):
            person['presence_rule']=person['presence_rule'].replace(former,space)
        if neutral and presence_type(person)=='visible':
            person['presence_rule']=(person.get('presence_rule') or '')+'只取通道与墙面，不展示未指明的楼层或特定房门。'
    for entry in scene.get('catalog_review_bindings',()):
        if entry.get('asset_ids')==[old] and row['id'] in (entry.get('source_paragraph_ids') or []):
            entry['asset_ids']=[new]
    changes.append(dict(episode_id=eid,scene_id=scene.get('scene_id'),original_location_refs=[old],
                        location_refs=[new],source_paragraph_ids=[row['id']],reason='explicit_recalled_space'))

def reconcile(path,assets,names):
    """Operate on the already projected source once, before the first board."""
    from .relationship_look_continuity import _actions, _positive_time
    from group_vehicle_asset_policy import group_look
    changes=[]
    def owned(x,who):
        return (x in assets and assets[x].get('asset_type')=='LOOK'
                and assets[x].get('parent_asset_id')==who and not group_look(assets[x]))
    for i,(eid,scene,rows) in enumerate(path):
        _recall(eid,scene,rows,assets,changes)
        if not i or scene.get('time_layer','PRESENT')!='PRESENT':continue
        pe,prev,before=path[i-1]
        if prev.get('time_layer','PRESENT')!='PRESENT' or _RESET.search(_text(rows)):continue
        times={t for t in (_positive_time(before),_positive_time(rows)) if t}
        if len(times)>1:continue
        earlier=_on_screen(prev);people=_on_screen(scene)
        from .shot_wardrobe_state import _facts, _SWITCHBACK, _COAT
        same_location=(set(prev.get('location_refs') or ())==set(scene.get('location_refs') or ())
                       and len(scene.get('location_refs') or [])==1)
        inherited=any(_ANCHOR.search(x.get('presence_rule') or '') for x in people.values())
        for who,person in people.items():
            old=_exits(earlier.get(who,{}))
            new=_exits(person)
            if not old or not new or not names.get(who):continue
            if len(old)!=1 and not _SWITCH.search(earlier[who].get('presence_rule') or ''):continue
            last=old[-1]
            if (old==new and len(old)==1 and same_location and (pe==eid or inherited)
                    and not _facts(person.get('presence_rule') or '') and
                    not re.search(_COAT+'|面具|手套|换装|换衣|更衣',person.get('presence_rule') or '')
                    and not _SWITCHBACK.search(_text(rows)) and not _DRESSED.search(_text(rows))):
                prior=_facts(earlier[who].get('presence_rule') or '')
                if prior and not any(_SWITCHBACK.search(line) and re.search(_COAT+'|面具|手套',line) for line in _text(before).splitlines()):
                    keep={'on':'仍披着转交的大衣','off':'仍未穿已脱下的大衣','mask':'仍戴着面具','gloves':'仍戴着手套'}
                    if not re.search('大衣',earlier[who].get('presence_rule') or ''):
                        keep.update(on='仍披着转交的外套',off='仍未穿已脱下的外套')
                    _note(changes,eid,scene,who,old,'continued_layers','承接前场，'+'，'.join(keep[x] for x in prior)+'。')
            if not all(owned(x,who) for x in [last,*new]):continue
            others={n for key in people if key!=who for n in names.get(key,())}
            aliases=set(names[who])-others
            actions=_actions(rows)
            subject=[(a['id'],clause) for a in actions for clause in _person_action(a.get('text',''),aliases,others)]
            switches=[pid for pid,line in subject if _outfit_change(line)]
            if len(switches)==1:
                pivot=switches[0]
                lead=actions[:next(j for j,r in enumerate(actions) if r['id']==pivot)]
                # Keep both before/after looks only when the same actor is
                # present before the change. A guest merely entering is not.
                incoming=(_ANCHOR.search(person.get('presence_rule') or '') or
                          any(re.search(r'脱下|脱掉|解开|松开|走入|走进|推开|进门',r.get('text',''))
                              and any(n in r.get('text','').casefold() for n in aliases) for r in lead))
                if (lead and incoming and (pe==eid or _ANCHOR.search(person.get('presence_rule') or ''))
                        and any(any(n in r.get('text','').casefold() for n in aliases) for r in lead)):
                    other=[x for x in new if x!=last]
                    if len(other)==1 and not _SWITCH.search(person.get('presence_rule') or ''):
                        _note(changes,eid,scene,who,[last,other[0]],'source_outfit_boundary',
                              f'换装界点[{pivot}]。此前沿用第一套，从此处换好后用第二套。')
                # In the preparatory scene, touching the new garment did not
                # make it the worn look. Only restore a proven incoming LOOK.
                if pe==eid and i>=2 and len(new)==1 and new==old and not lead:
                    ppe,entry,opening=path[i-2]
                    initial=_exits(_on_screen(entry).get(who,{}))
                    prior_actions=_text(before)
                    if (len(initial)==1 and initial!=new and owned(initial[0],who) and
                        entry.get('time_layer','PRESENT')=='PRESENT' and
                        not _RESET.search(prior_actions) and (ppe==eid or re.search('化妆|造型|试衣|更衣|换装',_text(opening))) and
                        not _DRESSED.search(prior_actions) and
                        any(_PREP.search(line) for a in _actions(before) for line in _person_action(a.get('text',''),aliases,others))):
                        _note(changes,pe,prev,who,initial,'handling_not_wearing','此处只接触新衣，仍穿进场造型。')
                continue
            if (pe==eid or old==new or len(old)!=1 or len(new)!=1 or not _ANCHOR.search(person.get('presence_rule') or '')
                    or not any(_DRESSED.search(line) for _,line in subject)):continue
            # A close causal match across an episode cut can provide evidence
            # backwards. Require both the still-present prop and its result.
            tail=_text(_actions(before)[-4:])
            head=_text(actions[:4])
            anchors={m[1] for m in re.finditer(r'(?:撞落|打翻|撞翻|摔碎|推倒|打碎|碰倒|碰翻|砸碎|掀翻)([^。；，！？\n]{2,30})',tail)}
            if not any(any(word[-n:] in head for n in range(2,min(len(word),6)+1)) for word in anchors):continue
            if not re.search(r'翻倒|倒地|散落|一地|碎片|碎裂|打翻|翻落|翻了',head):continue
            if not any(n in tail.casefold() and n in head.casefold() for n in aliases):continue
            active=set(person.get('location_refs') or scene.get('location_refs') or [])
            for old_e,between,src in reversed(path[:i]):
                prior=_on_screen(between).get(who) or {}
                if (old_e!=pe or between.get('time_layer','PRESENT')!='PRESENT' or _exits(prior)!=old
                    or not active.intersection(prior.get('location_refs') or between.get('location_refs') or [])
                    or (_positive_time(src) and times and _positive_time(src) not in times)
                    or _RESET.search(_text(src)) or _DRESSED.search(_text(src))):break
                _note(changes,old_e,between,who,new,'unbroken_action_costume','跨集同一动作，按相邻原文明确的既有穿着延续。')
    return changes

def boundaries(payload):
    """Only issue a narrower set when merge proved a unique source switch."""
    out={}
    episode=(payload.get('formal_scene_relationships') or {}).get('episode') or {}
    for scene in episode.get('scenes',()):
        ids=scene.get('source_paragraph_ids') or []
        appearances={row['person_ref']:set(row['source_paragraph_ids']) for row in scene.get('source_form_windows') or ()}
        for person in scene.get('people',()):
            who=person.get('person_ref')
            if who in appearances and len(person.get('look_refs') or [])==1:
                out[scene['scene_id'],who]={pid:(person['look_refs'][0] if pid in appearances[who] else None) for pid in ids}
                continue
            rule=person.get('presence_rule') or ''
            looks=person.get('look_refs') or []
            match=_SWITCH.search(rule)
            if not match or match[1] not in ids or len(looks)!=2:continue
            k=ids.index(match[1])
            out[scene['scene_id'],person['person_ref']]={pid:looks[int(i>=k)] for i,pid in enumerate(ids)}
    return out
