"""Carry selected LOOKs only along source-grounded, unbroken scene transitions."""
import re

from .catalog_scope_evidence import _person_names, physical_key
from .missing_look import _source_blocks
from .presence import presence_type
from .snapshot_copy import copy_data

# Explicit breaks or scripted wardrobe changes outrank every carry cue.
_BREAK = re.compile(r'次日|翌日|第二天|另一日|另一天|[数几一二三四五六七八九十0-9]+(?:天|日|个月|小时|年)后|过了.*(?:天|小时)|闪回|回忆|梦境|隔天|次晨|翌晨|later that|next day|days? later|years? later|flashback',re.I)
_CHANGE = re.compile(r'换(?:上|下|装|衣|了|成|过)|脱(?:下|去|掉|了|外套|衣服)|穿(?:上|回|好|着|戴)|身穿|一身(?:[^\u3002\uff0c]{0,12})(?:装|裙|服|衣|袍|西装)|褪下|更衣|改穿|changes? (?:clothes|outfit|into)|takes? off|puts? on|wearing',re.I)
_WARDROBE_SWITCH = re.compile(r'换(?:上|下|装|衣|了|成)|更衣|改穿|穿(?:上|回)|changes? (?:clothes|outfit|into)|puts? on',re.I)
_EXPLICIT_JOIN = re.compile(r'紧接|接上(?:一集|集|场)|承接|immediately continues?',re.I)
_CONTINUED_HEADING = re.compile(r'[（(]\s*(?:续|续上场|continued|cont\.?)[)）]', re.I)
_LAYER = re.compile(r'(?:脱(?:下|掉|去|了)|解下|披上|穿(?:上|回))\s*(?:了|身上|自己的|那件|一件|的|[黑白蓝灰]色?){0,4}(?:外套|披风|大衣|夹克|风衣)|(?:takes?|taking|puts?|putting) (?:off|on) (?:\w+ ){0,3}(?:coat|jacket|cloak)\b',re.I)
_FORM = re.compile(r'变身|变成(?:了)?(?:人|狼|巨|兽)|化为|化作|恢复(?:了)?(?:人形|原形|真身)|剪(?:短|掉)(?:了)?(?:头发|长发)|烧焦|燎黑|\b(?:transforms?|shifts? into|changes? back|reverts? to)\b',re.I)
_HISTORICAL = re.compile(r'闪回|回忆画面|旧照|老照片|旧相片|照片[中上里]|相册|录像里|监控画面|多年前|学生时代|旧影|flashback|old (?:photograph|photo|footage)',re.I)
_LINK = re.compile(r'紧接|接上(?:一集|集|场)|承接|接着|仍在|依旧|只剩|继续|still|continues?|immediately|moments? later',re.I)
_REACTION = re.compile(r'脸.{0,3}(?:白|红|沉|变)|转头|抓住|甩开|挣脱|回过神|后退|前倾|抬(?:头|眼|手)|只剩|仍|接着|继续|turns?|grasps?|reacts?',re.I)
_ESCORT = re.compile(r'(?:保安|护卫|侍卫|守卫|警卫|警察|士兵|guards?|officers?)',re.I)
_MOTION = re.compile(r'拖|带走|带下|带离|推出|押|架起|拽|扯|推搡|拉走|drag|escort|push|lead away',re.I)
_AREA = re.compile(r'^(.*?)(停车场|车库|舞台|车厢|大厅|走廊|客厅|餐厅|玄关|庭院|院落|病房|病室|教室|办公室|parking (?:lot|garage)|stage|hallway|living room)(?:[·・ ]?(?:入口|出口|角落|墙边|门口|台前|侧边|旁|边|前|后|上|内|外|大屏前|led·大屏前|豪车旁|车旁|尽头|entry|exit|corner|side))?$',re.I)
_TIME = re.compile(r'(?:^|[\s/｜|])(?:白天|日|夜|晨|暮|晚上|清晨|黄昏|day|night)(?=$|[\s/｜|])',re.I)
_ARRIVAL_STOP = re.compile(r'(?:车|车辆|轿车|车队|汽车|SUV)[^。！？\n]{0,65}(?:停在|停下|停稳|驶停)', re.I)
_ARRIVAL_EXIT = re.compile(r'(?:车门[^。！？\n]{0,14}(?:打开|敞开)|(?:打开|推开|拉开)[^。！？\n]{0,9}车门)')
_TRANSFER_LAYER = re.compile(r'脱(?:下|掉|去)[^。！？\n]{0,12}外套[^。！？\n]{0,22}(?:裹住|披在)')
_CARRIED_LAYER = re.compile(r'(?:裹着|披着)[^。！？\n]{0,22}外套')
_GO_TO_PERSON = re.compile(r'(?:现在|立刻|马上|这就)[^。！？\n]{0,12}(?:去见|过去见|去找|赶去见)\s*')
_EVENT_ANCHOR = re.compile(r'红毯|婚礼宣誓台|奠基台|颁奖舞台|red carpet',re.I)
_ESTATE = re.compile(r'^(.{2,24}?(?:老宅|祖宅|庄园|别墅|酒店|大院|会馆|剧院))')
_APPROACH = re.compile(r'(?:朝|向)[^。！？\n]{1,24}(?:走来|走去)|走到[^。！？\n]{1,16}(?:门口|门外|入口)')
_ENTER = re.compile(r'进去(?:找|见|问)|走进去|从[^。！？\n]{1,12}(?:门|入口)进')
_DOOR_ARRIVAL = re.compile(r'(?:门|院门)[^。！？\n]{0,8}(?:被|让)[^。！？\n]{0,14}(?:踹|推|撞)开|跨进(?:院子|房间|屋里)|走进(?:院内|屋内)')
_RESULT_PROP = re.compile(r'被[^，。！？]{1,9}的([^，。！？\s]{3,10})(?=[，。！？]|$)')
_RESULT_STAIN = re.compile(r'(裤腿|袖口|衣襟)上的([^，。！？\s]{2,9})(?=[，。！？]|$)')
_RESULT_INJURY = re.compile(r'(?:疼|痛)得在([^，。！？\s]{2,8})上(?:打滚|蜷缩|挣扎)')
_INCIDENT = re.compile(r'泼|砸|跌|摔|撞|撕|扇|磕|划伤|烫伤|湿透')
_OPENING_TIME = r'(?:(?:次日|翌日|第二天)(?:清晨|早晨|上午|中午|下午|夜晚)?[。！；，]\s*)?'
_WORN = re.compile(r'(?:正)?(?:穿着|身穿|穿上|换上)\s*([^。！？；，,\n]{1,48})')
_CLASSES = (('燕尾服', r'燕尾服'), ('黑色长外套', r'黑[^。！？；，,]{0,8}(?:风衣|大衣)'),
            ('白色无袖背心', r'白[^。！？；，,]{0,5}(?:无袖)?背心'), ('礼服', r'礼服'))


def _positive_time(rows):
    for row in rows:
        if row.get('kind')=='scene':
            m=_TIME.search(row.get('text',''))
            if m:
                value=m[0].strip('/｜| ').lower()
                return {'白天':'日','day':'日','晚上':'夜','night':'夜','清晨':'晨','黄昏':'暮'}.get(value,value)
    return None


def _area(place):
    return _AREA.fullmatch(physical_key(place))


def _same_area(a,b):
    a,b=physical_key(a),physical_key(b)
    if a and a==b:return True
    m,n=_area(a),_area(b)
    if not m or not n or m[2]!=n[2]:return False
    # Distinct explicit geographic qualifiers never imply the same space.
    x,y=m[1].strip('·'),n[1].strip('·')
    return not (x and y and x!=y)


def _actions(rows):
    return [row for row in rows if row.get('kind') in ('action','narration')
            and not (row.get('analysis_only') or row.get('uncertain'))]


def _names_in(text,names):
    return any(len(name)>=2 and name in text.casefold() for name in names)


def _same_episode_order(a,b):
    if a==b:return True
    m,n=re.fullmatch(r'EP(\d+)',a or ''),re.fullmatch(r'EP(\d+)',b or '')
    return bool(m and n and int(n[1])==int(m[1])+1)


def _scene_rows(scene,blocks):
    return [blocks[pid] for pid in scene.get('source_paragraph_ids',()) if pid in blocks]


def _same_location(left,right):
    left_refs=set(left.get('location_refs') or ())
    right_refs=set(right.get('location_refs') or ())
    return bool(left_refs and right_refs and left_refs.intersection(right_refs)) or _same_area(left.get('place'),right.get('place'))


def _written_result(opening,previous):
    """Recognize the continued physical result of an incident seen before the cut."""
    if any(prop in previous for prop in _RESULT_PROP.findall(opening)):
        return True
    if not _INCIDENT.search(previous):
        return False
    return (any(garment in previous and stain in previous for garment,stain in _RESULT_STAIN.findall(opening))
            or any(area in previous for area in _RESULT_INJURY.findall(opening)))


def _wardrobe_change(text, names, other_names, pattern=_CHANGE, *, keep_layers=False):
    for sentence in re.split(r'[。！？；，,\n]',text if keep_layers else _LAYER.sub('',text)):
        for match in pattern.finditer(sentence):
            before,after=sentence[:match.start()],sentence[match.end():]
            lower=before.casefold()
            last=lambda aliases:max((lower.rfind(n) for n in aliases if len(n)>=2),default=-1)
            owner=last(names)
            other=max(map(last,other_names),default=-1)
            if owner>=0 and owner>=other:
                return True
            if other>=0 or any(
                   any(re.search(r'的\s*'+re.escape(name),after,re.I) for name in other if len(name)>=2)
                   for other in other_names):
                continue
            if re.match(r'^\s*[一两二三四五六七八九十0-9]+\s*[名位个]',before):
                continue
            return True
    return False


def _transition(prev,cur,names,other_names,new_people_names=()):
    old,new=prev['rows'],cur['rows']
    if not old or not new:return None
    if not _same_episode_order(prev['episode_id'],cur['episode_id']):return None
    old_scene,new_scene=prev['scene'],cur['scene']
    if (old_scene.get('time_layer')!=new_scene.get('time_layer') or new_scene.get('return_to')):return None
    old_time,new_time=_positive_time(old),_positive_time(new)
    if old_time and new_time and old_time!=new_time:return None
    header=[r for r in new if r.get('kind')=='scene']
    actions=_actions(new);prior_actions=_actions(old)
    action_text='\n'.join(r.get('text','') for r in actions)
    opening='\n'.join(r.get('text','') for r in actions[:2])
    onset='\n'.join(r.get('text','') for r in actions[:4])
    prev_tail='\n'.join(r.get('text','') for r in prior_actions[-4:])
    if _BREAK.search(opening+'\n'+'\n'.join(r.get('text','') for r in header)) or _HISTORICAL.search(action_text):
        return None
    others=[*other_names,*new_people_names]
    if any(_wardrobe_change(action_text,names,others,p) for p in (_CHANGE,_FORM)):
        return None
    same_location=_same_location(old_scene,new_scene)
    if same_location:
        if any(_CONTINUED_HEADING.search(row.get('text','')) for row in header):
            return 'continued_scene_heading'
        # Dialogue staging is evidence, but the words a character says are not.
        preceding='\n'.join(row['text'] if row['kind']!='dialogue' else re.split(r'[:：]',row['text'],maxsplit=1)[0]
                            for row in old if row['kind'] in ('action','narration','dialogue'))
        # A consequence involving the same cast at the same location can bridge
        # an unmarked cut even when the camera followed another character.
        if other_names and _written_result(opening,preceding):
            return 'same_location_continues_written_result'
    estate_a=_ESTATE.match(physical_key(old_scene.get('place')))
    estate_b=_ESTATE.match(physical_key(new_scene.get('place')))
    shared_place=bool((set(old_scene.get('location_refs',())) & set(new_scene.get('location_refs',())))
                      or (estate_a and estate_b and estate_a[1]==estate_b[1]))
    if shared_place or new_people_names or _TRANSFER_LAYER.search(prev_tail):
        if shared_place and _ARRIVAL_STOP.search(prev_tail) and _ARRIVAL_EXIT.search(onset):
            return 'same_vehicle_arrival'
        if _TRANSFER_LAYER.search(prev_tail) and _CARRIED_LAYER.search(onset):
            return 'visible_garment_transfer_continues'
        if new_people_names:
            for row in old[-6:]:
                destination=_GO_TO_PERSON.search(row.get('text','')) if row.get('kind')=='dialogue' else None
                if destination and any(_names_in(row['text'][destination.end():],other)
                                       and _names_in(onset,other) for other in new_people_names):
                    return 'immediate_visit_to_named_person'
                if (destination and re.search(r'备车|叫车|开车',row['text'][:destination.start()])
                        and re.search(r'看守所|探视室|会见室',new_scene.get('place') or '')
                        and re.search(r'手铐|防弹玻璃|探视窗口',onset)):
                    return 'immediate_departure_for_custody_visit'
    # No new source scene heading: adjacent parts of the same source scene.
    if prev['episode_id']==cur['episode_id'] and not header and same_location:
        return 'same_source_scene'
    if _EXPLICIT_JOIN.search(opening) and (_names_in(opening,names) or _same_area(old_scene.get('place'),new_scene.get('place'))):
        return 'explicit_source_continuation'
    if (same_location and (prev['episode_id']!=cur['episode_id'] or not header)
            and old_time and old_time==new_time and other_names and not actions
            and any(row.get('kind')=='dialogue' for row in new)
            and any(row.get('kind')=='dialogue' for row in old[-4:])):
        return 'same_conversation'
    if _LINK.search(opening) and _same_area(old_scene.get('place'),new_scene.get('place')) and (_names_in(opening,names) or len(other_names)==0):
        return 'same_area_explicit_continuation'
    # A shared escort and explicitly named passenger/person being moved from
    # one place to the next is a continuous action even across different LOC IDs.
    for a in prior_actions[-6:]:
        t=a['text']
        if not (_ESCORT.search(t) and _MOTION.search(t) and _names_in(t,names)):continue
        for b in actions[:2]:
            u=b['text']
            if _ESCORT.search(u) and _MOTION.search(u) and _names_in(u,names):
                return 'explicit_escort_movement'
    if _same_area(old_scene.get('place'),new_scene.get('place')):
        if _names_in(opening,names) and _REACTION.search(opening):
            # A named character reacts to the same named participant who was
            # interacting in the preceding scene; no inference from location alone.
            if any(_names_in(opening,other) and (
                _names_in(prev_tail,other) or any(_names_in(r.get('speaker') or '',other)
                    for r in old[-8:] if r.get('kind')=='dialogue'))
                for other in other_names):
                return 'same_area_reaction_to_existing_people'
        if _LINK.search(opening) and _names_in(prev_tail,names):
            return 'same_area_continuing_action'
    return None


def _same_event_cutaway(path, person_ref, names_by_person):
    if len(path)<3:
        return False
    common_places=set(path[0]['scene'].get('location_refs',[]))
    common_event=None
    for index,row in enumerate(path):
        scene=row['scene']; rows=row['rows']
        if scene.get('time_layer')!='PRESENT' or scene.get('return_to'):
            return False
        if index and not _same_episode_order(path[index-1]['episode_id'],row['episode_id']):
            return False
        actions=_actions(rows)
        text='\n'.join(r.get('text','') for r in rows if r.get('kind')=='scene' or r in actions[:4])
        action_text='\n'.join(r.get('text','') for r in actions)
        other_names=[names_by_person[p['person_ref']] for p in scene.get('people',[])
                     if p.get('person_ref')!=person_ref and p.get('person_ref') in names_by_person]
        if _BREAK.search(text) or _HISTORICAL.search(action_text) or (index and any(
                _wardrobe_change(action_text,names_by_person[person_ref],other_names,pattern)
                for pattern in (_CHANGE,_FORM))):
            return False
        common_places.intersection_update(scene.get('location_refs',[]))
        events={m[0].casefold() for m in _EVENT_ANCHOR.finditer(text)}
        common_event=events if common_event is None else common_event & events
    times={stamp for row in path if (stamp:=_positive_time(row['rows']))}
    if len(times)>1:
        return False
    if common_places and (common_event or any(_CONTINUED_HEADING.search(row['text'])
                                               for row in path[-1]['rows'] if row['kind']=='scene')):
        return True
    if len(path)==3 and _same_location(path[0]['scene'],path[-1]['scene']):
        entry, arrival = path[-2:]
        estates=[_ESTATE.match(physical_key(row['scene'].get('place'))) for row in path]
        if all(estates) and len({m[1] for m in estates})==1:
            incoming={p['person_ref'] for p in entry['scene'].get('people',()) if presence_type(p)=='visible'}
            entered={p['person_ref'] for p in arrival['scene'].get('people',()) if presence_type(p)=='visible'}
            visitors=(incoming & entered)-{person_ref}
            approach='\n'.join(row['text'] for row in _actions(entry['rows']))
            intent='\n'.join(row['text'] for row in entry['rows'] if row['kind']=='dialogue')
            opening='\n'.join(row['text'] for row in _actions(arrival['rows'])[:3])
            return bool(visitors and _APPROACH.search(approach) and _ENTER.search(intent) and _DOOR_ARRIVAL.search(opening))
    return False


def _garment_key(text):
    for label, regex in _CLASSES:
        match=re.search(regex,text)
        if match:
            prefix=text[max(0,match.start()-15):match.end()]
            if label=='礼服':
                color=re.search(r'([黑白紫红蓝绿灰金银粉棕米])色[^。！？；，,]{0,8}礼服$',prefix)
                return (label,color[1]) if color else None
            color=re.search(r'黑|白',prefix)
            if label=='燕尾服' and not color:
                return None
            return label, color[0] if color else ''
    return None


# Damage/staining to a named wearer's own garment is also physical evidence.
# Require the name, clothing and physical state in one clause, not dialogue,
# a held prop, a description of another person or a vague scene-level cue.
_WORN_STATE=re.compile(
    r'(?:^|[。；！？\n])\s*[▲△※]?\s*(?P<name>[\w·. ]{2,28}?)'
    r'(?:的|(?:蹲|坐|站|跪|躺|趴)[^。；！？\n，,]{0,12}[，,]\s*(?:身上的|她的|他的)?)'
    r'(?P<item>[黑白红蓝绿紫粉黄](?:色)?(?:长|短)?裙(?:子)?)'
    r'(?:被[^，。！？；\n]{0,6}(?:浸透|染|打湿|弄脏|撕破)|沾(?:满|了|上)|湿透|破了|染上)')
def _skirt(text):
    m=re.search(r'([黑白红蓝绿紫粉黄])(?:色)?(长|短)?裙(?:子)?',text)
    return (m[1]+(m[2] or '')+'裙',m[1]) if m else None

_WEDDING_CLOTHES=re.compile(r'婚礼(?:华服|礼服|盛装)|小?花童(?:礼服|装)')
_WEDDING_START=re.compile(r'^\s*[△▲※]?\s*'+_OPENING_TIME)
_WEDDING_WORN=re.compile(
    r'\s*(?:两人|二人|三人|双方)?\s*(?:均|皆|都|各自|一同|同时)?\s*'
    r'(?:穿着|身穿|穿上|换上|身着)\s*(?:了)?(?:一件|一套|一袭|一身)?\s*')


def _wedding_cues(block,names):
    """Only a named subject directly wearing the specified garment counts."""
    from .catalog_wardrobe import _COORDINATE_WEARER
    aliases,pattern=names
    if not pattern:return
    text=block.get('text','').casefold()
    pos=_WEDDING_START.match(text).end()
    owners=[]
    while True:
        member=pattern.match(text,pos)
        if not member or len(member[0])<2 or len(aliases[member[0]])!=1:return
        owners.append(next(iter(aliases[member[0]])))
        join=_COORDINATE_WEARER.match(text,member.end())
        if not join:break
        pos=join.end()
    worn=_WEDDING_WORN.match(text,member.end())
    if not worn:return
    garment=_WEDDING_CLOTHES.match(text,worn.end())
    if not garment or not re.match(r'\s*(?:$|[。，！？；,;])',text[garment.end():]):return
    key=('花童' if '花童' in garment[0] else '婚礼','')
    for owner in dict.fromkeys(owners):
        yield dict(person_ref=owner,paragraph_id=block['id'],garment=garment[0],key=key)


def wardrobe_cues(sources,catalog):
    """Project exact source paragraphs for unambiguous named wearers."""
    people={a['asset_id']:_person_names(a) for a in catalog if a.get('asset_type')=='CHARACTER'}
    aliases={}
    for aid, variants in people.items():
        for name in variants:
            if len(name)>=2:
                aliases.setdefault(name,set()).add(aid)
    if not aliases:
        return {}
    from .missing_look import definition
    existing={(a.get('parent_asset_id'),key) for a in catalog if a.get('asset_type')=='LOOK'
              if (key:=_skirt(a.get('name') or '') or _skirt(str(definition(a).get('wardrobe_base') or '')))}
    named=re.compile(r'^\s*[△▲※]?\s*'+_OPENING_TIME+r'(?:堂堂[^。！？；，,\n]{0,10}?)?('
                     +'|'.join(map(re.escape,sorted(aliases,key=lambda n:(-len(n),n))))+
                     r')\s*[，,]?\s*(?:此刻|仍然|仍|刚刚|已经)?\s*'+_WORN.pattern,re.I)
    result={}
    wedding_names=None
    for source in sources:
        rows=result.setdefault(source['episode_id'],[])
        for block in _actions((source.get('draft') or {}).get('blocks',[])):
            if _WEDDING_CLOTHES.search(block.get('text','')):
                if wedding_names is None:
                    from .catalog_wardrobe import _clothing_subject_names
                    wedding_names=_clothing_subject_names([a for a in catalog if a.get('asset_type')=='CHARACTER'])
                rows.extend(cue for cue in _wedding_cues(block,wedding_names) if cue['person_ref'] in people)
            for worn in _WORN_STATE.finditer(block.get('text','')):
                matches=aliases.get(worn['name'].strip().casefold(),set())
                key=_skirt(worn['item'])
                if len(matches)==1 and (next(iter(matches)),key) in existing:
                    rows.append({'person_ref':next(iter(matches)),'paragraph_id':block['id'],
                                 'garment':worn['item'],'key':key})
            match=named.match(block.get('text',''))
            if not match or len(aliases[match[1].casefold()])!=1:continue
            garment=match[2]
            if key:=_garment_key(garment):
                rows.append({'person_ref':next(iter(aliases[match[1].casefold()])),
                             'paragraph_id':block['id'],'garment':garment,'key':key})
    return {eid:rows for eid,rows in result.items() if rows}


def _confirmed_daily_choices(review_bindings, verified_context, sources, blocks, assets):
    """Index trusted selections by source paragraph. The response cannot issue a lock."""
    from collections import defaultdict
    from .source_evidence_refs import local_evidence_ids
    found=defaultdict(set)
    versions={s['episode_id']:s.get('locked_version') for s in sources}
    for row in review_bindings:
        if row.get('resolution')!='visual_person':
            continue
        ids=row.get('asset_ids') or []
        for ref in ids:
            asset=assets.get(ref,{})
            owner=asset.get('parent_asset_id')
            if asset.get('asset_type')=='LOOK' and owner in ids:
                for pid in row['source_paragraph_ids']:
                    found[row['episode_id'],None,pid,owner].add(ref)
    for episode in (verified_context or {}).get('episodes',[]):
        eid=episode['episode_id']
        if eid not in versions:
            continue
        for row in episode.get('verified_gap_results',[]):
            refs=row.get('asset_ids') or []
            if (row.get('kind')!='MISSING_LOOK' or row.get('outcome') not in ('reuse','added')
                    or row.get('episode_id')!=eid or len(refs)!=1 or not row.get('scene_id')
                    or row.get('source_version')!=versions[eid]):
                continue
            look=assets.get(refs[0],{})
            owner=look.get('parent_asset_id')
            if look.get('asset_type')!='LOOK' or not owner or row.get('target_ref') not in (None,owner):
                continue
            paragraphs=row.get('target_source_evidence_ids') or [e.get('source_ref') for e in row.get('evidence',[])]
            for pid in local_evidence_ids(paragraphs,eid,list(blocks.get(eid,{}))):
                found[eid,row['scene_id'],pid,owner].add(refs[0])
    return found


def _split_flashback_cast(relationships,blocks,names,scope):
    """A header covers the whole numbered scene. Do not duplicate a role
    explicitly described as appearing only inside its separate flashback."""
    proof=[]
    for eid,entry in relationships['episodes'].items():
        scenes=entry.get('scenes') or []
        for current,cut in zip(scenes,scenes[1:]):
            if scope and current['scene_id'] not in scope.get(eid,()):continue
            if (current.get('time_layer')!='PRESENT' or cut.get('time_layer')!='FLASHBACK'
                    or cut.get('return_to')!=current['scene_id']):continue
            after={a['person_ref'] for a in cut['people'] if presence_type(a)=='visible'}
            before_text='\n'.join((b.get('speaker') if b.get('kind')=='dialogue' else b.get('text')) or ''
                for b in _scene_rows(current,blocks[eid]) if b.get('kind') in ('dialogue','action','narration')).casefold()
            for actor in current['people'][:]:
                owner=actor['person_ref']
                if owner not in after or actor.get('look_refs') or presence_type(actor)!='visible':continue
                note=actor.get('presence_rule') or ''
                if not re.search(r'闪回(?:画面)?中|(?:in|during) (?:the |a )?flashback',note,re.I):continue
                if not names.get(owner) or any(name in before_text for name in names[owner]):continue
                current['people'].remove(actor)
                proof.append({'episode_id':eid,'scene_id':current['scene_id'],'person_ref':owner,
                              'reason':'separately_scoped_flashback','actual_scene_id':cut['scene_id']})
    return proof


_EVENT_ITEMS = re.compile(r'戒指盒|红毯|祭坛|婚纱|典礼|宣誓台|颁奖台|手术台|婚宴|ring box|wedding aisle|altar|wedding gown',re.I)
_OUTER = re.compile(r'风衣|大衣|外套|披风|夹克|cloak|overcoat|jacket|trench coat',re.I)
_GARMENT = re.compile(r'病号服|病服|婚纱|燕尾服|西装(?!裤)|西服|衬衫|浴袍|睡衣|礼服|风衣|制服|长裙|短裙|\b(?:hospital gown|wedding gown|tuxedo|suit|pajamas|uniform|overcoat)\b',re.I)


_RETURN = re.compile(r'换回|穿回|chang(?:es|ed|ing) back into',re.I)


def _actor_transforms(text,names):
    return any(re.search(re.escape(n) + r'[^。！？；\n，,]{0,9}(?:' + _FORM.pattern + ')',text,re.I)
               for n in names if n)


def _named_return(text, names, owned):
    """Select only a unique, named return to an existing garment. Exclude props."""
    from .missing_look import definition
    matches = set()
    for n in names:
        if len(n) < 2:continue
        pattern=(r'(?:^|[▲△\s。，,;；！？])'+re.escape(n)+r'\s*(?:又|已|已经|重新)?(?:'+_RETURN.pattern+
                 r')(?:了)?([^。，；\n;,.!?]{0,28}?(?:工装长?裤|'+_GARMENT.pattern+r'))')
        for cue in re.finditer(pattern,text,re.I):
            item=cue[1].replace('工装长裤','工装裤').casefold()
            category=re.search('工装裤|'+_GARMENT.pattern,item,re.I)
            if not category or re.search(r'他人|别人的|她的|他的|借来|borrowed',item):continue
            color=re.search(r'[黑白深浅红蓝灰绿粉紫金银]色|\b(?:black|white|red|blue|gray|green)\b',item)
            for asset in owned:
                garment = (asset.get('name') or '')+' '+str(definition(asset).get('wardrobe_base') or '')
                base=re.split(r'[；;。]|(?:可选|临时)?外搭',garment,1)[0].replace('工装长裤','工装裤').casefold()
                if category[0] in base and (not color or color[0] in base):
                    matches.add(asset['asset_id'])
    return next(iter(matches)) if len(matches)==1 else None


def _base_for_transition(previous, current, person, old, assets, names, daily):
    """Keep an established base through one continuous event or a layer action.
    A special reference from a different episode cannot prove a costume change.
    """
    from .missing_look import definition
    from .outfit_policy import special
    now, before = current['scene'], previous['scene']
    eid = current['episode_id']
    refs, prior = person.get('look_refs') or [], old.get('look_refs') or []
    if (len(refs)!=1 or len(prior)!=1 or prior[0] not in assets or refs[0] not in assets
            or not _same_episode_order(previous['episode_id'],eid)
            or any(s.get('time_layer') not in ('PRESENT',None) or s.get('return_to') for s in (now,before))):
        return None
    target, base = assets[refs[0]],assets[prior[0]]
    if any(a.get('parent_asset_id')!=person['person_ref'] for a in (target,base)):return None
    rows = current['rows']
    text = '\n'.join(row['text'] for row in _actions(rows))
    past = '\n'.join(row['text'] for row in _actions(previous['rows']))
    if not text or not past:return None
    opening = '\n'.join(r['text'] for r in rows if r['kind']=='scene') + '\n' + text[:180]
    transforms = _actor_transforms(text,names)
    if (_BREAK.search(opening) or _HISTORICAL.search(text) or transforms
            or re.search(r'换上|换回|换了|换装|更衣|改穿|换下|changes? (?:clothes|into)',text,re.I)):
        return None
    rule = person.get('presence_rule') or ''
    earlier = old.get('presence_rule') or ''
    usage = definition(target).get('usage_rules') or {}
    assigned = usage.get('episode_ids') or []
    outside = special(target) and isinstance(assigned,list) and assigned and eid not in assigned
    if special(target) and not outside:return None
    if prior[0] not in daily and not outside:return None
    def category(asset):
        primary = (asset.get('name') or '')
        design = re.split(r'[；;。]|(?:可选|临时)?外搭',str(definition(asset).get('wardrobe_base') or ''),1)[0]
        return set(_GARMENT.findall(primary) or _GARMENT.findall(design))
    expected, chosen = category(base), category(target)
    if outside and chosen.intersection(_GARMENT.findall(text)):
        return None
    # If anyone may be changing into the proposed clothing, the model's
    # explicit assignment wins. Never infer ownership from an item in hand.
    observed = set(_GARMENT.findall(text))
    active = set(_GARMENT.findall(rule))
    if (chosen-expected) & active and not outside:return None
    if (_same_location(before,now) and set(_EVENT_ITEMS.findall(text)) & set(_EVENT_ITEMS.findall(past))
            and expected & active and not (active-expected)):
        return 'ongoing_event_base'
    layers = set(_OUTER.findall(rule))
    if layers and (layers & set(_OUTER.findall(earlier))) and (
            layers & set(_OUTER.findall(text)) or re.search(r'继续披|仍穿着|仍披着|沿用',rule)):
        if not ((observed & chosen) - expected):
            return 'outer_layer_only'
    if not outside and refs!=prior:return None
    clothing = expected & observed
    if (clothing and expected.intersection(_GARMENT.findall(earlier))
            and (any(re.search(re.escape(n)+r'[^。！？\n]{0,42}(?:他的|她的|身上的|穿着|身穿|衣着|一身|的)'
                              +r'[^。！？\n]{0,7}'+re.escape(g)+r'(?:翻领|衣襟|袖口|衣摆|下摆|领口|[，。])',text,re.I)
                     for n in names if n for g in clothing)
                 or ('西装' in clothing and '领带' in rule and '领带' in text
                     and re.search(r'(?:他的|她的)西装翻领',text) and any(n in text for n in names)))):
        return 'visible_prior_outfit'
    if re.search(r'内搭不变|保留.{0,14}内搭|继续披',rule) and _OUTER.search(text):
        return 'outer_layer_only'
    if (re.search(r'病号服|病服|hospital gown',target.get('name',''),re.I)
            and re.search(r'病房|病床|ward|sickbed',text,re.I)
            and any(re.search(re.escape(n)+r'[^。！？\n]{0,22}(?:走到.{0,5}床边|推门|进门|走进|探望|探病|来到床前|walks? to the bedside)',text,re.I)
                    for n in names if n)):
        return 'visitor_keeps_outfit'
    return None


def apply(relationships,sources,catalog,*,scene_scope=None,previous_context=None,accepted_history=None,
          review_bindings=(),verified_context=None):
    """Apply one proven carry per visible identity, leaving ambiguous changes to the API."""
    from group_vehicle_asset_policy import group_look, look_allows_person
    from .daily_wardrobe_stages import defaults, daily_stage, before_start
    from .missing_look import definition
    from .uniform_visual_rules import scene_service_look
    from .service_scene_context import paragraph_headings
    blocks=_source_blocks(sources)
    assets={a['asset_id']:a for a in catalog}
    names={aid:_person_names(a) for aid,a in assets.items() if a.get('asset_type')=='CHARACTER'}
    split_proof=_split_flashback_cast(relationships,blocks,names,scene_scope)
    source_cues=wardrobe_cues(sources,catalog)
    looks_by_person={}
    explicit_by_source={}
    from .missing_look import _evidence
    from .outfit_policy import special,event_slot
    for asset in catalog:
        owner=asset.get('parent_asset_id')
        if asset.get('asset_type')!='LOOK' or owner not in names:
            continue
        design=definition(asset)
        garment=str(design.get('wardrobe_base') or asset.get('name') or '')
        key=None if re.search(r'或|\bor\b|/|／',garment,re.I) else _garment_key(garment)
        if key:
            looks_by_person.setdefault((owner,key),[]).append(asset['asset_id'])
        skirt=_skirt(asset.get('name') or '') or _skirt(garment)
        if skirt and skirt!=key:
            looks_by_person.setdefault((owner,skirt),[]).append(asset['asset_id'])
        if '花童' in garment or '花童' in (asset.get('name') or ''):
            looks_by_person.setdefault((owner,('花童','')),[]).append(asset['asset_id'])
        elif event_slot(asset)=='SPECIAL_WEDDING':
            looks_by_person.setdefault((owner,('婚礼','')),[]).append(asset['asset_id'])
        if special(asset):
            for ref in _evidence(asset,blocks):
                explicit_by_source.setdefault((owner,ref),[]).append(asset['asset_id'])
    from .outfit_policy import inventory, WEARING
    stock=inventory(catalog)
    phase_defaults=defaults(catalog, [source['episode_id'] for source in sources])
    daily={ref for ref,asset in assets.items() if daily_stage(asset)}
    confirmed=_confirmed_daily_choices(review_bindings,verified_context,sources,blocks,assets)
    history=list(accepted_history or ())
    if not history and previous_context:
        old=previous_context.get('source')
        scene=previous_context.get('scene')
        if isinstance(old,dict) and isinstance(scene,dict):
            prev_blocks=_source_blocks([old]).get(old['episode_id'],{})
            old_cues=wardrobe_cues([old],catalog).get(old['episode_id'],[])
            history=[{'episode_id':old['episode_id'],'scene':row,'rows':_scene_rows(row,prev_blocks),
                      'pending':{cue['person_ref']:cue['garment'] for cue in old_cues
                                 if cue['paragraph_id'] in row.get('source_paragraph_ids',[])
                                 and (cue['person_ref'],cue['key']) not in looks_by_person
                                 and any(p.get('person_ref')==cue['person_ref']
                                         and presence_type(p)=='visible' and p.get('look_refs')==[]
                                         for p in row.get('people',[]))}}
                     for row in [*previous_context.get('prior_scenes',[]),scene]]
    proof=split_proof
    for source in sources:
        eid=source['episode_id']
        entry=relationships.get('episodes',{}).get(eid,{})
        scenes=entry.get('scenes',[])
        duty_headings=paragraph_headings(blocks.get(eid,{}).values())
        if not scenes:
            history=[]
            continue
        for scene in scenes:
            current={'episode_id':eid,'scene':scene,'rows':_scene_rows(scene,blocks.get(eid,{})),
                     'pending':{}}
            scope=(scene_scope or {}).get(eid)
            carried=set()
            if scope is not None and scene.get('scene_id') not in scope:
                history=[*history[-2:],current]
                continue
            new_people={p['person_ref']:p for p in scene.get('people',[])
                        if presence_type(p)=='visible' and isinstance(p.get('person_ref'),str)}
            current_text='\n'.join(row.get('text','') for row in _actions(current['rows']))
            def ordinary(aid, refs):
                if not refs or not all(x in daily and assets[x].get('parent_asset_id')==aid for x in refs):
                    return False
                rule=new_people[aid].get('presence_rule') or ''
                if (_HISTORICAL.search(current_text) or _HISTORICAL.search(rule)
                        or (len(refs)>1 and (_FORM.search(rule) or _CHANGE.search(rule)
                            or re.search(r'剪发|换发型|变为|换造型|换回|before and after',rule,re.I)))):
                    return False
                others=[names[x] for x in new_people if x!=aid and names.get(x)]
                return not any(_wardrobe_change(current_text,names.get(aid,()),others,p)
                               for p in (_CHANGE,_FORM))
            explicit={}
            paragraph_ids=scene.get('source_paragraph_ids',[])
            # A daily portrait is often returned alongside the explicitly
            # selected garment as face identity. It is not a second costume.
            for owner,person in new_people.items():
                refs=person.get('look_refs') or []
                if len(refs)!=2 or sum(k in daily for k in refs)!=1:continue
                if not all(assets.get(k,{}).get('parent_asset_id')==owner for k in refs):continue
                chosen=next(k for k in refs if k not in daily)
                if not special(assets[chosen]):continue
                rule=person.get('presence_rule') or ''
                other=[names[k] for k in new_people if k!=owner and k in names]
                if any(_wardrobe_change(current_text,names.get(owner,()),other,p) for p in (_WARDROBE_SWITCH,_FORM)):continue
                if re.search(r'先穿|换装|换成|又换|穿回|换上|换下|before and after|changes? (?:back )?into',rule,re.I):continue
                anchored=any(chosen in explicit_by_source.get((owner,eid+':'+pid),()) for pid in paragraph_ids)
                follows=bool(re.search(r'延续|沿用|承接|仍穿|continues? (?:in|wearing)|same (?:outfit|gown)',rule,re.I)
                     and history and any(p.get('person_ref')==owner and p.get('look_refs')==[chosen]
                                         for p in history[-1]['scene'].get('people',())))
                if not anchored and not follows:continue
                person['look_refs']=[chosen];carried.add(owner)
                proof.append(dict(episode_id=eid,scene_id=scene.get('scene_id'),person_ref=owner,
                             original_look_refs=refs,look_refs=[chosen],reason='single_active_event_garment'))
            confirmed_in_scene={}
            for aid,person in (new_people.items() if confirmed else ()):
                refs=set().union(*(confirmed.get((eid,sid,pid,aid),()) for pid in paragraph_ids
                                   for sid in (None,scene.get('scene_id'))))
                if refs:
                    confirmed_in_scene[aid]=refs
                    if person.get('look_refs') and set(person['look_refs']) <= refs:
                        carried.add(aid)
            for cue in source_cues.get(eid,[]):
                if cue['person_ref'] in new_people and cue['paragraph_id'] in paragraph_ids:
                    explicit.setdefault(cue['person_ref'],[]).append(cue)
            if _RETURN.search(current_text) and scene.get('time_layer') in (None,'PRESENT'):
                for aid,person in new_people.items():
                    prior=person.get('look_refs') or []
                    if aid in carried or len(prior)!=1 or aid in explicit:continue
                    unique=[n for n in names.get(aid,()) if sum(n in ns for ns in names.values())==1]
                    choice=_named_return(current_text,unique,[a for a in catalog if a.get('asset_type')=='LOOK'
                            and a.get('parent_asset_id')==aid and not group_look(a)])
                    if not choice:continue
                    carried.add(aid)
                    if choice!=prior[0]:
                        person['look_refs']=[choice]
                        proof.append({'episode_id':eid,'scene_id':scene.get('scene_id'),'person_ref':aid,
                                      'original_look_refs':prior,'look_refs':[choice],'reason':'source_return_to_existing_look'})
            # A written layer change can preserve a base outfit, unless the source
            # actually names this actor's selected outfit as the item worn now.
            for aid,person in new_people.items():
                refs=person.get('look_refs') or []
                if len(refs)!=1 or refs[0] not in daily or not before_start(assets[refs[0]],eid):
                    continue
                look=assets[refs[0]]
                if look.get('parent_asset_id')!=aid:
                    continue
                labels=[label.casefold() for label in (look.get('name'),definition(look).get('wardrobe_base'))
                        if isinstance(label,str) and len(label.strip())>=2]
                for clause in re.split(r'[，。！？；,;\n]',current_text.casefold()):
                    worn=WEARING.search(clause)
                    if not worn or not labels:
                        continue
                    subject=clause[:worn.start()].rstrip()
                    subject=subject.lstrip('▲△◆ ')
                    if len(subject)<2 or subject not in names[aid] or sum(subject in aliases for aliases in names.values())!=1:
                        continue
                    item=re.sub(r'^(?:了|一件|一套|那件|那套|自己的)\s*','',clause[worn.end():].lstrip())
                    if any(label in worn[0] or item.startswith(label) for label in labels):
                        carried.add(aid)
                        break
            for aid,cues in explicit.items():
                if aid in carried:
                    continue
                keys={cue['key'] for cue in cues}
                new=new_people[aid]
                prior=new.get('look_refs') or []
                carried.add(aid)
                cue_ids={cue['paragraph_id'] for cue in cues}
                action_text='\n'.join(row['text'] for row in _actions(current['rows']) if row['id'] not in cue_ids)
                others=[names[x] for x in new_people if x!=aid and x in names]
                if len(keys)!=1 or len(prior)>1 or _wardrobe_change(action_text,names[aid],others,_WARDROBE_SWITCH):
                    continue
                # The full-series decision is indexed by wearer and the exact
                # wearing action. Colour may be outside wardrobe_base. Do not
                # erase a grounded choice on a failed literal name match.
                anchored=set().union(*(explicit_by_source.get((aid,eid+':'+pid),()) for pid in cue_ids))
                key=next(iter(keys))
                choices=looks_by_person.get((aid,key),[])
                if len(anchored)==1:
                    ref=next(iter(anchored))
                    fields=definition(assets[ref])
                    fabric=' '.join(str(value or '') for value in (
                        fields.get('color'),fields.get('wardrobe_base'),assets[ref].get('name')))
                    if key[0] in fabric and (not key[1] or key[1] in fabric):
                        choices=[ref]
                if not choices:
                    garment=cues[0]['garment']
                    budget=stock.get(aid,{})
                    if budget.get('remaining')==0 and len(prior)==1 and prior[0] in budget['look_ids']:
                        # Preserve the model's owned choice and original wardrobe detail.
                        # Never erase the only binding to open an impossible extra gap.
                        note=new.get('presence_rule') or ''
                        if garment not in note:
                            new['presence_rule']=(note+' 本场按原文穿着'+garment+'。').strip()
                        continue
                    _record_outfit_gap(entry,eid,aid,paragraph_ids,[cue['paragraph_id'] for cue in cues],
                                       '原稿明确穿着 '+garment+'，目录缺少对应造型。')
                    current['pending'][aid]=garment
                    new['look_refs']=[]
                    if prior:
                        proof.append({'episode_id':eid,'scene_id':scene.get('scene_id'),'person_ref':aid,
                                      'original_look_refs':prior,'look_refs':[],'reason':'explicit_garment_missing'})
                    continue
                if len(choices)==1 and prior!=choices:
                    new['look_refs']=list(choices)
                    proof.append({'episode_id':eid,'scene_id':scene.get('scene_id'),'person_ref':aid,
                                  'original_look_refs':prior,'look_refs':list(choices),'reason':'explicit_garment'})
            # Exact source changes and locked multi-look actions already won above.
            for aid, person in new_people.items():
                if aid in carried:
                    continue
                choice=scene_service_look(scene,current['rows'],person,assets,duty_headings)
                if not choice:
                    continue
                carried.add(aid)
                prior=person.get('look_refs') or []
                if prior!=[choice]:
                    person['look_refs']=[choice]
                    proof.append({'episode_id':eid,'scene_id':scene.get('scene_id'),'person_ref':aid,
                                  'original_look_refs':prior,'look_refs':[choice],'reason':'scene_service_setting'})
            if history:
                # Keep proofs in the same order as the frozen scene roster.
                for aid in new_people:
                    if aid in carried:
                        continue
                    selected=None
                    for index in range(len(history)-1,-1,-1):
                        previous=history[index]
                        old_people={p['person_ref']:p for p in previous['scene'].get('people',[])
                                    if presence_type(p)=='visible' and isinstance(p.get('person_ref'),str)}
                        if aid not in old_people:
                            continue
                        if not names.get(aid):
                            break
                        if index==len(history)-1:
                            reason=_base_for_transition(previous,current,new_people[aid],old_people[aid],
                                                        assets,names[aid],daily) or _transition(previous,current,names[aid],
                                [names[x] for x in new_people if x in old_people and x!=aid and names.get(x)],
                                [names[x] for x in new_people if x not in old_people and names.get(x)])
                        else:
                            reason='same_event_after_cutaway' if _same_event_cutaway(
                                [*history[index:],current],aid,names) else None
                        if reason:
                            selected=(previous,old_people[aid],reason)
                        break
                    if selected is None:
                        continue
                    previous,old,reason=selected
                    new=new_people[aid]
                    prior=old.get('look_refs') or [];current_looks=new.get('look_refs') or []
                    garment=previous['pending'].get(aid)
                    if not prior and garment and len(current_looks)<=1:
                        evidence=next((row['id'] for row in _actions(current['rows'])
                                       if _names_in(row.get('text',''),names[aid])),None)
                        if evidence:
                            _record_outfit_gap(entry,eid,aid,paragraph_ids,[evidence],
                                '延续同一剧情中 '+previous['scene']['scene_id']+' 明示的 '+garment+'，目录缺少对应造型。')
                            current['pending'][aid]=garment
                            new['look_refs']=[]
                            carried.add(aid)
                            proof.append({'episode_id':eid,'scene_id':scene.get('scene_id'),'person_ref':aid,
                                          'previous_scene_id':previous['scene']['scene_id'],
                                          'original_look_refs':current_looks,'look_refs':[],
                                          'reason':'pending_outfit_continuation'})
                        continue
                    if len(prior)!=1 or not names.get(aid):
                        continue
                    if len(current_looks)>1 and not ordinary(aid,current_looks):
                        continue
                    if not all(ref in assets and look_allows_person(assets[ref],aid) and not group_look(assets[ref])
                               for ref in [*prior, *current_looks]):
                        continue
                    carried.add(aid)
                    if prior==current_looks:
                        continue
                    new['look_refs']=list(prior)
                    if reason in ('visitor_keeps_outfit','visible_prior_outfit'):
                        # Do not pass an incompatible old costume instruction on to the storyboard.
                        rule=new.get('presence_rule') or ''
                        label=assets[prior[0]].get('name')
                        if label and rule:
                            invalid = '病号服|病服|hospital gown' if reason=='visitor_keeps_outfit' else '长风衣|风衣|overcoat'
                            rule=re.sub(r'^(?:承接[^；。]{0,30}，)?(?:穿|身穿|穿着)[^；。]{0,22}(?:'+invalid+r')(?=[；。])',
                                        lambda _: '沿用'+label,rule,flags=re.I)
                            new['presence_rule']=re.sub(r'[；，](?:'+invalid+r')仍穿着(?=[。；]|$)','',rule,flags=re.I)
                    proof.append({'episode_id':eid,'scene_id':scene.get('scene_id'),'person_ref':aid,
                        'previous_episode_id':previous['episode_id'],'previous_scene_id':previous['scene'].get('scene_id'),
                        'original_look_refs':current_looks,'look_refs':list(prior),'reason':reason})
            # Changes by one actor do not suspend the daily stages of the others.
            primary = phase_defaults.get(eid, {})
            headings=[row.get('text','') for row in current['rows'] if row['kind']=='scene']
            continued=any(_CONTINUED_HEADING.search(text) for text in headings)
            if (scene.get('time_layer') in (None,'PRESENT') and not scene.get('return_to') and current['rows']
                    and not any(_HISTORICAL.search(text) or '梦境' in text for text in headings)):
                for person in scene.get('people',[]):
                    aid=person.get('person_ref')
                    expected=primary.get(aid)
                    prior=person.get('look_refs') or []
                    if (aid in carried or presence_type(person)!='visible' or prior==[expected]
                            or not ordinary(aid,prior)):
                        continue
                    future=[ref for ref in prior if before_start(assets[ref],eid)]
                    if future:
                        # An exact garment/layer written for this actor outranks its planned debut.
                        others=[names[x] for x in new_people if x!=aid and names.get(x)]
                        if _wardrobe_change(current_text,names.get(aid,()),others,WEARING,keep_layers=True):
                            continue
                    elif not expected or continued or scene.get('time_layer')!='PRESENT':
                        continue
                    confirmed_refs=confirmed_in_scene.get(aid) or set()
                    if continued:
                        expected=None  # The heading alone cannot identify the preceding outfit.
                    if confirmed_refs and future:
                        expected=next(iter(confirmed_refs)) if len(confirmed_refs)==1 else None
                    if expected and look_allows_person(assets.get(expected,{}),aid):
                        chosen=[expected]
                        reason='confirmed_scene_look' if expected in confirmed_refs else 'locked_daily_phase'
                    elif future:
                        chosen=[ref for ref in prior if ref not in future]
                        reason='daily_phase_not_started'
                        if not chosen:
                            from .catalog_scope_evidence import person_anchor
                            evidence=[r['id'] for r in current['rows'] if person_anchor(r,names.get(aid,()))]
                            if not evidence:
                                # The conflict concerns the selected reference of this visible roster
                                # entry. Record the original scene scope without inventing a wearer.
                                evidence=[r['id'] for r in current['rows'] if r.get('kind') in ('action','dialogue','narration','scene')
                                          and not (r.get('analysis_only') or r.get('uncertain'))]
                            if not evidence:
                                continue
                            _record_outfit_gap(entry,eid,aid,paragraph_ids,evidence,
                                '回包选择的本人日常造型尚未到登记起始集。请核对本场原文及本人已有造型。')
                    else:
                        continue
                    person['look_refs']=chosen
                    proof.append({'episode_id':eid,'scene_id':scene.get('scene_id'),'person_ref':aid,
                                  'original_look_refs':prior,'look_refs':chosen,'reason':reason})
            history=[*history[-2:],current]
    if accepted_history is not None:
        accepted_history[:]=history
    return proof


def _record_outfit_gap(entry, episode_id, person_ref, paragraph_ids, evidence, description):
    from .source_evidence_refs import local_evidence_ids
    unresolved=entry.setdefault('unresolved',[])
    record=next((hint for hint in unresolved if hint.get('kind')=='MISSING_LOOK'
                 and hint.get('target_ref')==person_ref
                 and local_evidence_ids(hint.get('source_evidence_ids',[]),episode_id,paragraph_ids)),None)
    if record:
        known=set(local_evidence_ids(record['source_evidence_ids'],episode_id,paragraph_ids))
        record['source_evidence_ids'].extend(pid for pid in evidence if pid not in known)
    else:
        unresolved.append({'kind':'MISSING_LOOK','target_ref':person_ref,
                           'description':description,'source_evidence_ids':evidence})


def project_pending_looks(relationships, sources, catalog, *, scene_scope=None):
    """Keep a declared outfit gap attached to adjoining scenes of the same event."""
    from .source_evidence_refs import local_evidence_ids

    blocks = _source_blocks(sources)
    names = {a['asset_id']: _person_names(a) for a in catalog if a.get('asset_type') == 'CHARACTER'}
    proof = []
    for source in sources:
        eid = source['episode_id']
        entry = relationships.get('episodes', {}).get(eid, {})
        hints = [h for h in entry.get('unresolved', []) if isinstance(h, dict)
                 and h.get('kind') == 'MISSING_LOOK' and isinstance(h.get('target_ref'), str)]
        if not hints:
            continue
        rows = blocks.get(eid, {})
        previous, previous_people, pending = None, set(), {}
        for scene in entry.get('scenes', []):
            scene_id = scene['scene_id']
            paragraph_ids = scene.get('source_paragraph_ids', [])
            scene_rows = _scene_rows(scene, rows)
            visible = {person['person_ref']: person for person in scene.get('people', [])
                       if presence_type(person) == 'visible' and person.get('person_ref') in names}
            selected = (scene_scope or {}).get(eid)
            locations = scene.get('location_refs', [])
            time = _positive_time(scene_rows)
            stage = (scene_id, locations, time, scene.get('time_layer'))
            current = {}
            can_continue = (previous and len(locations) == 1 and locations == previous[1]
                            and time and time == previous[2] and stage[3] == previous[3]
                            and not scene.get('return_to'))
            if can_continue:
                context = '\n'.join(row.get('text', '') for row in scene_rows
                                    if row.get('kind') in ('scene', 'action', 'narration'))
                can_continue = not (_BREAK.search(context) or _HISTORICAL.search(context))
            continuing_people = previous_people & visible.keys()
            for aid, person in visible.items():
                if person.get('look_refs') != []:
                    continue
                direct = [hint for hint in hints if hint['target_ref'] == aid and
                          local_evidence_ids(hint.get('source_evidence_ids') or [], eid, paragraph_ids)]
                if len(direct) == 1:
                    current[aid] = direct[0]
                    continue
                if (direct or not can_continue or aid not in pending
                        or any(_wardrobe_change(context,names[aid],[names[x] for x in visible if x!=aid],p)
                               for p in (_CHANGE,_FORM))
                        or len(continuing_people) < 2
                        or (selected is not None and scene_id not in selected)):
                    continue
                evidence = next((row['id'] for row in _actions(scene_rows)
                                 if _names_in(row.get('text', ''), names[aid])), None)
                if not evidence:
                    continue
                hint = pending[aid]
                hint['source_evidence_ids'] = [*hint['source_evidence_ids'], evidence]
                current[aid] = hint
                proof.append({'episode_id': eid, 'scene_id': scene_id, 'person_ref': aid,
                              'previous_scene_id': previous[0], 'source_evidence_ids': [evidence],
                              'reason': 'pending_look_in_same_event'})
            previous, previous_people, pending = stage, set(visible), current
    return proof


def previous_context(project,sources,confirmed_sources=None):
    """Read the preceding episode's accepted trailing scenes and source paragraphs."""
    if not sources:return None
    order=[row['id'] for row in project.get('episodes',[])]
    try:i=order.index(sources[0]['episode_id'])
    except ValueError:return None
    if i==0:return None
    eid=order[i-1]
    st=project.get('planning_staging') or {}
    for batch in st.get('batches',[]):
        entry=(batch.get('relationships') or {}).get('episodes',{}).get(eid)
        if entry and entry.get('scenes'):
            if confirmed_sources is None:
                from . import native
                from .planning import compact_sources
                from formal_scene_relationships import planning_request
                selected=[r for r in native.rows_for(project) if r['episode_id']==eid]
                if not selected:return None
                _,payload=planning_request(selected,())
                source=compact_sources(payload['confirmed_sources'])[0]
            else:
                # The caller already projected this snapshot. Keep its rows intact.
                source=next((row for row in confirmed_sources if row['episode_id']==eid),None)
                if source is None:return None
                source=copy_data(source)
            if (batch.get('source_versions',{}).get(eid)!=source.get('locked_version')
                    or batch.get('catalog_sha256')!=(st.get('frozen') or {}).get('catalog_sha256')):return None
            trailing=copy_data(entry['scenes'][-3:])
            scene=trailing[-1]
            ids={pid for row in trailing for pid in row.get('source_paragraph_ids',[])}
            source['draft']['blocks']=[b for b in source['draft']['blocks'] if b['id'] in ids]
            return {'source':source,'scene':scene,'prior_scenes':trailing[:-1]}
    return None
