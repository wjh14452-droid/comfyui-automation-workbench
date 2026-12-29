"""Compact complete wardrobe transport. A design appears once, next to its selection.

Only the model chooses the phase, special wardrobe, appearance and evidence.
The adapter expands those choices into the existing saved LOOK contract.
"""
import itertools
import re
import json
from collections import Counter
from . import wardrobe_leads
from .catalog_update_slots import _distinct
from .text_rules import ASSET_WARDROBE_RULE
from .uniform_visual_rules import SETTING_ZH, DOMESTIC_ZH

WIRE='r52_catalog_wardrobe_scene_slots_v4'
PHASES=('EARLY','MIDDLE','LATE')
TEXT={'type':'string'}


def _record(props):
    return {'type':'object','additionalProperties':False,'required':list(props),'properties':props}


def _enum(ids):
    return {'type':'string','enum':list(ids)}


def _daily_options(payload,original):
    """A phase can fill a vacancy, never create a fourth daily outfit."""
    eligible=list(dict.fromkeys(s['person_ref'] for s in payload['new_daily_slots']))
    current=payload['existing_lead_looks']
    options=[]
    limits=[]
    for who in eligible:
        old=[s['asset_id'] for s in current if s['parent_asset_id']==who and not s.get('special')]
        limits.append({'person_ref':who,'daily_on_file':old,'new_count':max(0,3-len(old)),
                       **({'only_if_lead':True} if who in (payload.get('lead_candidates') or {}) else {})})
        # All placements of the existing garments remain available to the director.
        for phases in itertools.permutations(PHASES,min(3,len(old))):
            used=dict(zip(phases,old))
            options.append(_record({'person_ref':_enum([who]),
                **{stage:(_enum([used[stage]]) if stage in used else {'$ref':'#/$defs/NewDaily'}) for stage in PHASES},
                'MIDDLE_START':{'$ref':'#/$defs/Start'},'LATE_START':{'$ref':'#/$defs/Start'}}))
    if not options:return original,limits
    return {**original,'items':options[0] if len(options)==1 else {'anyOf':options}},limits


# Retain wardrobe and story-transition dialogue in addition to every stage
# direction. Do not send unrelated conversation or empty formatting lines.
_PHASE=re.compile(
    r'衣|服|裙|袍|外套|西装|婚纱|穿|换装|装扮|乔装|披上|制服|化妆|婚礼|结婚|离婚|订婚|宴会|舞会|周年|'
    r'住院|出院|怀孕|生子|毕业|上任|入职|离职|辞职|出国|回国|搬家|重生|前世|今生|闪回|回忆|多年|[年月天]后|'
    r'\b(?:dress\w*|wear\w*|wore|worn|clothes|costume|outfit|suit|uniform|gown|robe|coat|jacket|'
    r'put on|take off|change into|wedding|marr\w+|divorc\w+|engag\w+|gala|banquet|hospital|pregnan\w*|'
    r'graduat\w+|new job|promot\w+|resign\w*|moving|flashback|previous life|(?:years?|months?|days?) later)\b',re.I)


def _projection(payload,review):
    refs={ref for item in review.values() for ref in item['cues']}
    for key in ('lead_characters','event_characters','existing_lead_looks','existing_event_looks'):
        for item in payload.get(key,()):
            if isinstance(item,dict):
                refs.update(r for r in item.get('evidence') or () if isinstance(r,str))
    result=[]
    for ep in payload['confirmed_sources']:
        eid=ep['episode_id']
        rows=ep['draft']['blocks']
        # In dialogue-only scenes the lines themselves establish the cast.
        spoken_only=set()
        start=0
        for stop in [i for i,b in enumerate(rows) if b.get('kind')=='scene']+[len(rows)]:
            scene=rows[start:stop]
            if not any(b.get('kind')=='action' for b in scene):
                spoken_only.update(b['id'] for b in scene if b.get('kind')=='dialogue')
            start=stop
        paragraphs={}
        for b in rows:
            pid=b['id']
            text=b['text'].strip()
            if not text:continue
            if (b.get('kind')!='dialogue' or pid in spoken_only or eid+':'+pid in refs
                    or _PHASE.search(text) or b.get('uncertain')):
                paragraphs[pid]=text
        result.append({'episode_id':eid,'paragraphs':paragraphs})
    return result


def outgoing(request):
    if not request.get('catalog_wardrobe_finalize') or request.get('catalog_wardrobe_repair'):return request
    fmt=request.get('response_format') or {}
    spec=fmt.get('json_schema') or {}
    if spec.get('name')!='r52_catalog_wardrobe_final_v7':return request
    payload=request['payload']
    schema=spec['schema']
    props=schema['properties']
    if 'assignments' not in props or 'event_scene_reviews' not in props:return request
    assignments,limits=_daily_options(payload,props['assignments'])
    episodes=[s['episode_id'] for s in payload['confirmed_sources']]
    style={'name':TEXT,'wardrobe_base':TEXT,'color':TEXT,'description':TEXT}
    nominees=payload.get('lead_candidates') or {}
    ordinary=Counter(slot['person_ref'] for slot in wardrobe_leads.event_slots(payload,()))
    owners={}
    for slot in wardrobe_leads.event_slots(payload,nominees):
        owners.setdefault(slot['person_ref'],[]).append(slot)
    defs={'Start':{'anyOf':[_enum(episodes),{'type':'null'}]},
          'NewDaily':_record({**style,'source_ref':TEXT})}
    from .catalog_wardrobe import design_options
    from .missing_look import _source_blocks
    blocks=_source_blocks(payload['confirmed_sources'])
    allowed={cue['source_ref']:set(design_options(cue,blocks)) for group in payload.get('event_scene_candidates',[])
             for cue in group['candidates'] if cue.get('possible_look_slots')}
    special={};review={}
    for person,slots in owners.items():
        available={cat for row in slots for cat in row.get('allowed_look_slots',[row['look_slot']])}
        cues={}
        for scene in payload.get('event_scene_candidates',[]):
            for cue in scene['candidates']:
                if 'possible_wearers' in cue and person not in cue['possible_wearers']:continue
                options=allowed.get(cue['source_ref'],available)&available
                if not options:continue
                ref=cue['source_ref']
                roles=cue.get('performers')
                if roles and person not in roles:options.discard('SOURCE_SCENE')
                if not options:continue
                cues[ref]={'slots':sorted(options)}
                if roles and person in roles:cues[ref]['disguise_as']=roles[person]
        if not cues:continue
        # Only complete designs consume slots. Per-wearer budget is a hard
        # upper bound, not a request to use every opportunity.
        capacity=min(len(slots),len(cues))
        limit=min(ordinary[person],capacity)
        review[person]={'max_new':limit,'cues':cues}
        if capacity>limit:review[person]['max_new_if_lead']=capacity
        entries={}
        for ref,cue in cues.items():
            modes=[{'type':'null'},_record({**style,'look_slot':_enum(cue['slots'])})]
            prior=[r for r in entries if set(cues[r]['slots']).intersection(cue['slots'])]
            if prior:modes.append(_enum(prior))
            entries[ref]={'anyOf':modes}
        special[person]=_record(entries)
    fields={k:v for k,v in props.items() if k not in ('assignments','new_assets','event_scene_reviews')}
    fields.update(assignments=assignments,special_by_person=_record(special))
    schema={**_record(fields),'$defs':defs}
    system=('只返回一个完整JSON对象，不写开场白或解释。全剧服装设计。confirmed_sources按原编号保留各场与动作、服装及阶段相关对白和引用依据。未列出的对白不能用来推断换装。先按剧情决定日常阶段，再核准特殊穿着。'+ASSET_WARDROBE_RULE+SETTING_ZH+
        (DOMESTIC_ZH if DOMESTIC_ZH in request.get('system','') else '')+
        '每位出镜主角一条assignments，EARLY、MIDDLE、LATE三格。查daily_limits：daily_on_file列出的本人原日常装必须各用一次，'
        '在合适的格直接填原编号。其余格填写新设计对象，数量严格等于new_count。'
        '新设计写name、wardrobe_base、color、description和一个本人在该阶段出场的原文source_ref（EP集号:P段落号）。'
        '三套各不相同，日常装未明示的外观注明为设计建议。MIDDLE_START、LATE_START是首次进入对应阶段的普通日常戏集号，'
        '按人物处境和原剧情变化选，未发生可填null。闪回、特殊场合或连续动作不强制换装。'
        'special_by_person按special_review人物分组，每人逐个填写本人cues的原文键，按集号和段号到confirmed_sources读取唯一原文。每个键只有一种答案。'
        '原文有本人适用依据且确需新图才填设计对象，含name、wardrobe_base、color、description和本条slots内的look_slot，优先具体类别。'
        '确实穿着同一款特殊装可直接填该人前面首次设计的原文键字符串，不再设计。不同款式不可互引。'
        '其余一律填null，包括别人在穿、道具、日常穿搭、细节变化、可用现有设计的款式和无独立出图必要的衣物。'
        '同条原文提及多人时按各自实际穿着判断。睡袍、睡裙和礼服不能互相替代。仅出现宴会厅或卧室不构成换装。'
        '参考wardrobe_inventory。max_new是本人新增特殊装上限，不要求填满。配角优先保留剧情关键且不可替代的独立设计，超限的次要细节填null。'
        'disguise_as为该人明确扮演的对象，工作台统一分配新编号。')
    if 'lead_review' in fields:
        system+=wardrobe_leads.REVIEW_RULE
        system+=('只有本次lead_review确认的本人才能使用daily_limits中only_if_lead的日常装名额，'
                 '如有max_new_if_lead则用它替换max_new，不能相加。其他候选人仍按max_new。')
    # Remove unused reserved daily IDs from the prompt. Assignment to an empty
    # slot already determines its ID unambiguously.
    body={k:v for k,v in payload.items() if k not in ('new_daily_slots','reserved_asset_ids','new_event_slots',
                                                        'event_scene_candidates','confirmed_sources')}
    if nominees:
        body['lead_candidates']={k:{f:v for f,v in row.items() if f!='extra_slots_if_lead'} for k,row in nominees.items()}
    body['daily_limits']=limits
    body['special_review']=review
    # Keep the complete frozen source in _wardrobe_request for local restore.
    body['confirmed_sources']=_projection(payload,review)
    why=problem_text(request.get('_wardrobe_wire_issue'))
    if why:system+='\n本批重新完整交付。上次未通过项 '+why
    elif body.get('wardrobe_retry_feedback'):
        system+='\n按 wardrobe_retry_feedback.issues 核对上次的错误。本次仍按 daily_limits、special_review 完整交付，旧编号仅用于定位。'
    return {**request,'system':system,'payload':body,'_wardrobe_request':payload,
            'response_format':{**fmt,'json_schema':{**spec,'name':WIRE,'schema':schema}}}


# Only codes and issued coordinates cross the diagnostic boundary. Do not echo
# model text, design descriptions or arbitrary exception messages in a retry.
_REASONS={
    'shape':'按本次发放的字段返回完整对象，日常装填 assignments，特殊装填 special_by_person。',
    'design':'新设计应填齐名称、服装基础款、色彩、描述及指定的原文编号或服装类别。',
    'daily':'核对 daily_limits，只选本人已有日常装，每个编号用一次，新增数量按 new_count。',
    'wearers':'special_by_person 必须按 special_review 逐人填写，不漏人或增加人物。',
    'cues':'逐项填写该人物的原文键，无需独立造型时填 null，不删键或增加键。',
    'reuse':'只能引用本人先前已交付设计且本处允许的同类造型原文键。',
    'slot':'服装类别限本处 slots 列出的选项，无本人依据时填 null。',
    'budget':'新设计超过本人 max_new，仅本次确认主角可按 max_new_if_lead。按原文复用同款，次要细节不单独建图。',
    'variant':'独立穿着证据或可用编号不足，同一款沿用首次设计的原文键。',
    'format':'服装结果无法按本次格式读取，请逐项核对必填字段和类型，返回唯一完整的 JSON 对象。',
}


class _SlotError(ValueError):
    def __init__(self,code,person=None,ref=None):
        self.problem={'schema':WIRE,'code':code}
        if re.fullmatch(r'CHR_[A-Za-z0-9_]{1,48}',str(person)):
            self.problem['person']=person
        if re.fullmatch(r'EP[0-9]{1,6}:P[0-9]{1,12}',str(ref)):
            self.problem['source_ref']=ref
        super().__init__(problem_text(self.problem))


def problem_text(problem):
    if not isinstance(problem,dict) or problem.get('schema')!=WIRE:return ''
    reason=_REASONS.get(str(problem.get('code')))
    if not reason:return ''
    owner,ref=problem.get('person'),problem.get('source_ref')
    prefix=['全剧服装规划']
    if isinstance(owner,str) and re.fullmatch(r'CHR_[A-Za-z0-9_]{1,48}',owner):prefix.append(owner)
    if isinstance(ref,str) and re.fullmatch(r'EP[0-9]{1,6}:P[0-9]{1,12}',ref):prefix.append(ref)
    return ' '.join(prefix)+' '+reason


def _asset(lookup,aid,owner,slot,design,refs,phase=None):
    needed={'name','wardrobe_base','color','description','source_ref' if phase else 'look_slot'}
    if set(design)!=needed or any(not isinstance(design[k],str) or not design[k].strip() for k in needed):
        raise _SlotError('design',owner,next(iter(refs),None))
    person=lookup[owner]
    name=person['name']
    desc=design['description']
    episodes=list(dict.fromkeys(r.split(':',1)[0] for r in refs))
    definition={'_extra_fields':[],'entity_kind':'character_look','character_name':name,
        'source_name':person.get('source_name') or name,'description':desc,
        'description_origin':'design_suggestion' if phase else 'source_fact',
        'identity_reference_mode':'character','group_vehicle_asset_policy':None,'group_visual_policy':None,
        'look_slot':slot,'wardrobe_base':design['wardrobe_base'],'color':design['color'],
        'condition':None,'crowd_reference':False,'own_face_description':None,'phase_usage':[phase] if phase else None,
        'setting_context':None,'source_notes':None,'stable_visual_attributes':None,
        'visual_age':None,'visual_stage':None,
        'usage_rules':{'_extra_fields':[],'episode_ids':episodes,'evidence_paragraph_ids':refs,
                       'special_trigger':None if phase else design['name'],
                       'phases':[phase] if phase else None,'start_event':None,'end_event':None}}
    return {'_extra_fields':[],'asset_type':'LOOK','asset_id':aid,'parent_asset_id':owner,'name':design['name'],
            'description':desc,'definition_status':'LOCKED','scope':phase or slot,'definition':definition,'evidence':refs}


def _choose_slot(options,category):
    eligible=[s for s in options if category in s.get('allowed_look_slots',[s['look_slot']])]
    # Use exact slots before any flexible or contingent slot.
    return min(eligible,key=lambda s:(s['look_slot']!=category,len(s.get('allowed_look_slots',[]))),default=None)


def _specials(request,names,entries,promoted):
    from .wardrobe_evidence import distinct_variant,EVENT_LOOKS
    from .missing_look import _source_blocks
    payload=request['_wardrobe_request']
    review=request['payload']['special_review']
    if not isinstance(entries,dict) or set(entries)!=set(review):raise _SlotError('wearers')
    scenes={row['scene_ref']:{} for row in payload['event_scene_candidates']}
    location={cue['source_ref']:row['scene_ref'] for row in payload['event_scene_candidates'] for cue in row['candidates']}
    choices=wardrobe_leads.event_slots(payload,promoted)
    assets=[];blocks=None
    for owner,entry in entries.items():
        cues=review[owner]['cues']
        if not isinstance(entry,dict) or set(entry)!=set(cues):
            raise _SlotError('cues',owner,next((k for k in cues if not isinstance(entry,dict) or k not in entry),None))
        designs={}
        for ref,cue in cues.items():
            value=entry[ref]
            if value is None:continue
            if isinstance(value,str):
                if value not in designs or designs[value][0]['look_slot'] not in cue['slots']:
                    raise _SlotError('reuse',owner,ref)
                designs[value][1].append(ref)
            elif isinstance(value,dict) and value.get('look_slot') in cue['slots']:
                designs[ref]=(dict(value),[ref])
            else:raise _SlotError('slot',owner,ref)
        available=[s for s in choices if s['person_ref']==owner]
        prior={}
        if len(designs)>len(available):raise _SlotError('budget',owner)
        for design,refs in designs.values():
            category=design['look_slot']
            slot=_choose_slot(available,category)
            if slot is None and category in EVENT_LOOKS and category in prior:
                # An explicitly different garment in the same event category
                # may have a dedicated source-specific slot for this person.
                if blocks is None:blocks=_source_blocks(payload['confirmed_sources'])
                if all(distinct_variant({'evidence':refs},{'evidence':old},category,blocks) for old in prior[category]):
                    slot=_choose_slot(available,'SOURCE_SCENE')
                    design['look_slot']='SOURCE_SCENE'
            if slot is None:raise _SlotError('variant',owner,refs[0])
            prior.setdefault(category,[]).append(refs)
            available.remove(slot)
            aid=slot['asset_id']
            asset=_asset(names,aid,owner,design['look_slot'],design,refs)
            if design['look_slot']=='SOURCE_SCENE' and (role:=cues[refs[0]].get('disguise_as')):
                from .scene_evidence import mark_disguise
                mark_disguise(asset,names[owner]['name'],role)
            assets.append(asset)
            for ref in refs:scenes[location[ref]].setdefault(aid,[]).append(ref)
    reviews=[{'scene_ref':sid,'look_refs':list(by_id),
              'note':'；'.join(aid+' @ '+','.join(refs) for aid,refs in by_id.items()) or '本场不另指定特殊造型。'}
             for sid,by_id in scenes.items()]
    return assets,reviews


def decode(request,obj):
    schema=request['response_format']['json_schema']['schema']
    if set(obj)!=set(schema['properties']) or not isinstance(obj['assignments'],list):raise _SlotError('shape')
    payload=request['payload']
    daily={(r['person_ref'],r['stage']):r['asset_id'] for r in request['_wardrobe_request']['new_daily_slots']}
    old={v['person_ref']:v['daily_on_file'] for v in payload['daily_limits']}
    names={s['person_ref']:s for s in payload['event_characters']}
    names.update({s['asset_id']:s for s in payload['lead_characters']})
    names.update(payload.get('lead_candidates') or {})
    assets=[];assignments=[]
    for row in obj['assignments']:
        person=row['person_ref']
        item=dict(row)
        reused=[]
        for phase in PHASES:
            choice=row[phase]
            if isinstance(choice,str):
                if choice not in old[person] or choice in reused:raise _SlotError('daily',person)
                reused.append(choice)
            else:
                aid=daily[person,phase]
                assets.append(_asset(names,aid,person,'DAILY_'+phase,choice,[choice['source_ref']],phase))
                item[phase]=aid
        if len(reused)!=min(3,len(old[person])):raise _SlotError('daily',person)
        assignments.append(item)
    promoted=wardrobe_leads.promotions(request,obj)
    special,reviews=_specials(request,names,obj['special_by_person'],promoted)
    result={k:v for k,v in obj.items() if k!='special_by_person'}
    return {**result,'assignments':assignments,'new_assets':assets+special,'event_scene_reviews':reviews}


def restore(request,text,*,problem=None):
    spec=(request.get('response_format') or {}).get('json_schema') or {}
    if spec.get('name')!=WIRE:return text
    try:
        from .response_json import strict_wire_object
        obj=strict_wire_object(text,object_pairs_hook=_distinct)
        return json.dumps(decode(request,obj),ensure_ascii=False,separators=(',',':'))
    except (TypeError,KeyError,AttributeError,ValueError,RecursionError) as exc:
        if problem is not None:
            problem.update(exc.problem if isinstance(exc,_SlotError) else {'schema':WIRE,'code':'format'})
        return text
