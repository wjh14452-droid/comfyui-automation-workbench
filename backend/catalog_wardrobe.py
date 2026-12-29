import re
from collections import Counter, defaultdict
from .missing_look import _evidence, _source_blocks, definition
from .catalog_scope_evidence import _person_names
from .outfit_selection_rules import SOURCE_SCENE_LOOK
from .outfit_policy import (BASE_CONTEXT, BASE_SUGGESTIONS, explicit_trigger, STAGES, SCRIPT_WARDROBE, EVENT_LOOKS, LEAD_ROLES, event_slot, special,
                            inventory, WEARING, DISTINCT, state_change, design_key)
from . import wardrobe_leads
from .wardrobe_evidence import distinct_variant, on_body, variant_features, wearing
from .snapshot_copy import copy_data
from source_voice_syntax_v4 import DEVICE_VOICE, block_voice_source

BATCH_RULE = ('本批只登记confirmed_sources中实际出现的人物、场景与本批所需的基础参考。'
    '已有同一服装只沿用编号和增加有证据的适用范围，不重复建造型。'
    '匿名群像只交该群体在原稿场合的共同外观LOOK_A，保留适用范围，礼服等场合用装不另配群体日常装。'
    '英文短称仅在该短称确实是原文独立说话标签、且能唯一确认同一人物时登记为别名并保留对应证据。')
FINAL_MODE = 'R52_DAILY_WARDROBE_FINAL_V1'
STAGED_WIRE_VERSION = 'v7'
STAGED_WARDROBE = 'R52_STAGED_WARDROBE_V1'
WORN_CLOTHING = re.compile(
    r'身穿|身披|身上|衣领|衣袖|袖口|衣摆|衣襟|穿|换上|换下|脱下|一身|'
    r'\b(?:wear(?:s|ing)?|wore|worn|dressed in|clad in|put[s]? on|takes? off|sleeve|collar|hem)\b', re.I)
_HISTORICAL_IMAGE = re.compile(
    r'照片[上中里]|(?:旧|老)(?:照|照片|相片)|(?:屏幕|封面)[上中里]|期刊封面|闪回|回忆画面|回忆(?=[）)】])|'
    r'\b(?:flashback|old (?:photo|picture|footage)|in (?:the )?photo)\b', re.I)


def existing_events(catalog):
    result = []
    for row in catalog:
        slot = event_slot(row) or (SOURCE_SCENE_LOOK if row.get('asset_type')=='LOOK' and
                                    definition(row).get('look_slot')==SOURCE_SCENE_LOOK else None)
        if slot:
            result.append({'asset_id': row['asset_id'], 'person_ref': row.get('parent_asset_id'), 'look_slot': slot})
    return result


def group_base(person, look):
    """An explicitly shared primary look is the group's whole screen design.

    A wedding audience is not a bride changing from a daily look to a gown.
    Keep the source scope and category, never grant a personal LOOK this exemption.
    """
    if not person or person.get('asset_id')!=look.get('parent_asset_id'):
        return False
    owner, garment=definition(person),definition(look)
    return (garment.get('look_slot')=='LOOK_A' and owner.get('crowd_reference') is True
            and garment.get('crowd_reference') is True
            and not owner.get('group_visual_policy') and not garment.get('group_visual_policy')
            and not owner.get('lead_role') and owner.get('role_tier') not in ('LEAD','IMPORTANT'))


def _personal_special(person,look):
    return special(look) and not group_base(person,look)


def deferred_from_base(look):
    garment=str(definition(look).get('wardrobe_base') or '')
    return special(look) or bool(re.search(r'礼服|\b(?:formal gown|tuxedo)\b',garment,re.I))


_LATER_GARMENT = re.compile(
    r'[；;。]\s*(?:EP0*(\d+)|第\s*0*(\d+)\s*集)(?=[^；;。]{0,40}(?:场景使用|换穿|换上|改穿|换成|改为|wears?\b|changes? into\b))',re.I)


def _separate_later_garment(row, refs, blocks):
    """Keep the original design only when the source anchors both parts."""
    fields=definition(row)
    garment=str(fields.get('wardrobe_base') or '')
    cue=_LATER_GARMENT.search(garment)
    if not cue:return None
    digits=cue.group(1) or cue.group(2)
    if len(digits)>4:return None
    eid='EP%03d'%int(digits)
    before=[ref for ref in refs if ref.split(':')[0]<eid]
    later=[ref for ref in refs if ref.startswith(eid+':')]
    def grounded(values):
        return any(_wear_cue(str(blocks[e][b].get('text') or ''))
                   for e,b in (ref.split(':') for ref in values))
    base=garment[:cue.start()].strip()
    if not (base and grounded(before) and grounded(later)):
        return None
    usage=fields.get('usage_rules') or {}
    usage={**usage,'episode_ids':[e for e in usage.get('episode_ids') or [] if e<eid],
           'evidence_paragraph_ids':before}
    title=fields.get('source_name') or ''
    if not isinstance(title,str) or not title or re.search(r'与|以及|；|、|\band\b',title):title=base
    fields.update(wardrobe_base=base,description=base,source_name=title,usage_rules=usage)
    for k in ('stable_visual_attributes','condition','source_notes','color'):
        fields.pop(k,None)
    row.update(name=title,description=base,definition=fields,evidence=before)
    return {'code':'wardrobe_split_base_from_event','asset_id':row['asset_id'],
            'person_ref':row['parent_asset_id'],'source_refs':[ref for ref in refs if ref not in before]}


def _suggested_base(person, look, refs, blocks):
    # A model's design for a child's sole appearance is not evidence of a
    # scripted change. An explicit slot, trigger or worn outfit always wins.
    fields=definition(look)
    if (not refs or fields.get('look_slot')!='LOOK_A' or fields.get('description_origin')!='design_suggestion'
            or explicit_trigger(fields) or fields.get('group_visual_policy') or fields.get('crowd_reference')):
        return None
    slot=event_slot(look)
    if slot not in BASE_SUGGESTIONS:
        return None
    child=one_form(person) or re.fullmatch(
        r'(?:[一二三四五六七八九]|十[一二]?|[0-9]|1[0-2])岁',str(fields.get('visual_age') or ''))
    if not child or _event_evidence(look,slot,blocks):
        return None
    return slot


def _only_event_reference(person,look,blocks):
    """One attending extra can wear an event outfit as the sole reference.

    A special is never counted as a lead's daily design. Names and design
    suggestions alone are insufficient. Require the actual speakers' scene.
    """
    from .catalog_scope_evidence import _person_names,person_anchor,source_scene_index
    from .outfit_policy import wardrobe_tier
    if (not person or wardrobe_tier(person)!='ORDINARY' or one_form(person)
            or definition(person).get('role_tier')!='ORDINARY'
            or definition(person).get('crowd_reference') or definition(person).get('group_visual_policy')
            or definition(look).get('look_slot')!='LOOK_A'):return False
    slot=event_slot(look)
    if not slot and re.search(r'礼服|\b(?:formal gown|tuxedo)\b',str(definition(look).get('wardrobe_base') or ''),re.I):
        slot='SPECIAL_BANQUET'
    if slot not in ('SPECIAL_BANQUET','SPECIAL_WEDDING','SPECIAL_GRADUATION'):return False
    names=_person_names(person)
    index=source_scene_index(blocks)
    refs=set(_evidence(look,blocks))
    cited=set(_evidence(person,blocks))
    def grounded(ref):
        eid,row_id=ref.split(':',1)
        return ref in index and person_anchor(blocks[eid][row_id],names)
    real={index[ref] for ref in cited if grounded(ref)}
    # The actor can be the recipient of an action, with their own LOOK
    # anchored by a different line in that very scene. Keep the evidence
    # scoped to this owner, episode and scene. A name in dialogue never counts.
    if not real or not refs:return False
    if look.get('parent_asset_id')==person['asset_id']:
        actor_scenes={index[ref] for ref in cited if ref in index}
        real.update(index[ref] for ref in refs if index.get(ref) in actor_scenes and grounded(ref))
    if not real.intersection(index.get(ref) for ref in refs):return False
    claimed=set((definition(look).get('usage_rules') or {}).get('episode_ids') or ())
    if claimed-set(e for e,s in real):return False
    for eid,scene in real:
        if not scene:return False
        combined=' '.join(str(b.get('text') or '') for k,b in blocks[eid].items()
                          if index[eid+':'+k]==(eid,scene) and b.get('kind') in ('scene','action') and not b.get('uncertain'))
        if not EVENT_LOOKS[slot][1].search(combined):return False
    return True


def staged_bases(catalog, prior_ids, sources):
    """Only project unsaved LOOKs. Frozen designs and original receipts stay intact."""
    people={a['asset_id']:a for a in catalog if a['asset_type']=='CHARACTER'}
    owned=set()
    groups=defaultdict(list)
    for a in catalog:
        if a['asset_type']!='LOOK':continue
        owner=a.get('parent_asset_id')
        if a['asset_id'] in prior_ids:
            if not _personal_special(people.get(owner),a):owned.add(owner)
        elif owner in people:groups[owner].append(a)
    if not groups:return catalog,[]
    audit=[]
    omit=set()
    blocks=_source_blocks(sources)
    for owner,looks in groups.items():
        def defer(a):
            omit.add(a['asset_id'])
            audit.append({'code':'wardrobe_deferred_to_full_series','asset_id':a['asset_id'],
                          'person_ref':owner,'source_refs':_evidence(a,blocks),'event_slot':event_slot(a)})
        candidates=[]
        for a in looks:
            fields=definition(a)
            refs=_evidence(a,blocks)
            fields.pop(BASE_CONTEXT,None)
            if len(looks)==1 and owner not in owned:
                context=_suggested_base(people[owner],a,refs,blocks)
                if context:
                    a['definition']={**fields,BASE_CONTEXT:context}
                    audit.append({'code':'wardrobe_single_form_base','asset_id':a['asset_id'],
                                  'person_ref':owner,'source_refs':refs,'context':context})
            only_event=(len(looks)==1 and owner not in owned and deferred_from_base(a)
                        and _only_event_reference(people[owner],a,blocks))
            if only_event:
                audit.append({'code':'single_event_support_reference','person_ref':owner,'asset_id':a['asset_id'],'source_refs':refs})
            if deferred_from_base(a) and not only_event and not (refs and group_base(people[owner],a)):
                defer(a)
                continue
            if owner not in owned and (item:=_separate_later_garment(a,refs,blocks)):
                audit.append(item)
                refs=_evidence(a,blocks)
            usage=definition(a).get('usage_rules') or {}
            scope={e for e in usage.get('episode_ids') or [] if isinstance(e,str) and e in blocks}
            # No evidence or equal authority is not a reason to guess.
            candidates.append(((bool(refs),fields.get('description_origin')=='source_fact',len(scope)),a))
        if owner in owned:
            for _,a in candidates:defer(a)
            continue
        if not candidates:continue
        candidates.sort(key=lambda pair:pair[0],reverse=True)
        rank,keep=candidates[0]
        if len(candidates)>1:
            if not rank[0] or rank==candidates[1][0] or any(
                    definition(a).get('group_visual_policy') or definition(a).get('crowd_reference')
                    for _,a in candidates):continue
            for _,a in candidates[1:]:defer(a)
        if owner not in prior_ids and omit.intersection(a['asset_id'] for a in looks):
            p=people[owner]
            p['definition']={**definition(p),'wardrobe_look_count':1}
            keep['definition']={**definition(keep),'look_slot':'LOOK_A'}
    return [a for a in catalog if a['asset_id'] not in omit],audit


def one_form(person):
    from .chibi_identity import is_chibi
    from .character_audio import stage_of
    return (is_chibi(person) or stage_of(person) in ('infant','child')
            or str(definition(person).get('age_form','')).lower() in ('child','infant','toddler'))


_REQUIRES_WEAR={'SPECIAL_GRADUATION','SPECIAL_HOSPITAL'}
_CARRIED=re.compile(r'放在|叠好|折好|换下的|脱下的|手中|手上|手里|\b(?:carr(?:y|ies|ied|ying)|folded|hanging)\b',re.I)


def _supports_outfit(slot,text):
    """Keep a cue for scene review even when it cannot authorize a design."""
    if wearing(text):return True
    if _HANDLED.search(text) or _CARRIED.search(text):return False
    return slot not in _REQUIRES_WEAR or bool(WORN_CLOTHING.search(_NON_WEAR.sub('',text)))


def design_options(cue,blocks):
    eid,pid=cue['source_ref'].split(':',1)
    text=blocks.get(eid,{}).get(pid,{}).get('text','')
    return [slot for slot in cue['possible_look_slots']
            if slot==SOURCE_SCENE_LOOK or _supports_outfit(slot,text)]


def _event_evidence(look, slot, blocks, person=None):
    if slot==SOURCE_SCENE_LOOK:
        from .scene_evidence import source_scene_reasons
        return bool(source_scene_reasons(person or {},_evidence(look,blocks),blocks,()))
    _, words = EVENT_LOOKS[slot]
    for ref in _evidence(look,blocks):
        episode, pid = ref.split(':',1)
        scene = []
        found = False
        for key, row in blocks[episode].items():
            if row.get('kind')=='scene':
                if found:
                    break
                scene = []
            if not row.get('analysis_only') and row.get('kind') in ('scene','action'):
                scene.append(str(row.get('text') or ''))
            found = found or key==pid
        if found and any(words.search(text) and _supports_outfit(slot,text) for text in scene):
            return True
    return False


def _source_scene_refs(look, fields, person, blocks):
    explicit=fields.get('look_slot')==SOURCE_SCENE_LOOK
    usage=fields.get('usage_rules') or {}
    usage=usage if isinstance(usage,dict) else {}
    if not explicit and not _HISTORICAL_IMAGE.search(str(usage.get('special_trigger') or '')):
        return []
    names=_person_names(person) if not explicit else ()
    matches=[]
    for ref in _evidence(look,blocks):
        eid,pid=ref.split(':',1)
        block=blocks[eid][pid]
        if block.get('analysis_only') or block.get('uncertain'):
            continue
        text=str(block.get('text') or '')
        if ((block.get('kind')=='action' and
             (explicit or (_HISTORICAL_IMAGE.search(text) and any(n in text.casefold() for n in names))))
                or (explicit and block.get('kind')=='scene' and _HISTORICAL_IMAGE.search(text))):
            matches.append(ref)
    return matches


def _named_disguise(look,person,facts):
    """Use the same actor predicate for catalog checks and timeline switches."""
    from .scene_evidence import disguise_design,disguise_role
    return disguise_design(look) and any(disguise_role(person,t) for t in facts)


def _historical_scope_refs(blocks):
    from .source_flashbacks import inline_ranges

    historical = set()
    for episode, keyed in blocks.items():
        rows = list(keyed.values())
        inline = {i for start,end in inline_ranges(rows) for i in range(start,end+1)}
        heading_marked = False
        for index, row in enumerate(rows):
            if row.get('kind') == 'scene':
                heading_marked = bool(_HISTORICAL_IMAGE.search(str(row.get('text') or '')))
            if (heading_marked or index in inline) and not row.get('uncertain') and not row.get('analysis_only'):
                historical.add(episode+':'+row['id'])
    return historical


def check_wardrobe(previous, catalog, sources, *, base_only=False, scene_repair=False, phase_proofs=None):
    """Check additions against the frozen IDs without reopening older assets."""
    from .catalog_task_contract import CatalogValidationError

    existing = {row['asset_id'] for row in previous}
    people = {row['asset_id']:row for row in catalog if row.get('asset_type')=='CHARACTER'}
    budget=inventory([*previous,*(a for a in catalog if a['asset_id'] not in existing)])
    designs={}
    daily = Counter()
    used = Counter()
    event_ids = {}
    for row in previous:
        if row.get('asset_type')!='LOOK':
            continue
        owner=row.get('parent_asset_id')
        used[owner]+=1
        if key:=design_key(row):
            designs[owner,key]=row['asset_id']
        if _personal_special(people.get(owner),row):
            slot=event_slot(row)
            if slot:event_ids.setdefault((owner,slot),row['asset_id'])
        else:
            daily[owner]+=1
    blocks = _source_blocks(sources)
    historical = _historical_scope_refs(blocks) if scene_repair and not base_only else set()
    issues = []
    scoped_looks=[]
    by_id={a['asset_id']:a for a in catalog}
    # A model can deliver the special event and its source-specific variant
    # in either order. Verify the standard event first, preserving output order.
    additions=[row for row in catalog if row['asset_id'] not in existing and row.get('asset_type')=='LOOK']
    wardrobe_names=None
    for row in sorted(additions,key=lambda item:definition(item).get('look_slot')==SOURCE_SCENE_LOOK):
        aid,owner=row['asset_id'],row.get('parent_asset_id')
        entry=budget.get(owner,{})
        tier=entry.get('tier')
        cap=entry.get('total_limit')
        used[owner]+=1
        if cap is not None and used[owner]>cap:
            issues.append({'code':'WARDROBE_QUOTA','asset_id':aid,'person_ref':owner,
                'limit':cap,'message':f'{aid}：{owner} 全剧日常、特殊、旧照与场次专用造型合计最多 {cap} 套。请复用本人已有编号 '+ '、'.join(entry['look_ids'][:cap])+'，按原文保留本场状态。'})
            continue
        slot=event_slot(row)
        fields=definition(row)
        explicit=fields.get('look_slot')==SOURCE_SCENE_LOOK
        if scene_repair and not base_only and (slot or explicit):
            if wardrobe_names is None:
                wardrobe_names=_wardrobe_names(people.values())
            other=_other_explicit_wearer(row,slot,blocks,*wardrobe_names)
            if other:
                issues.append({'code':'WARDROBE_EVIDENCE','asset_id':aid,'person_ref':owner,
                               'message':f'{aid}：本条着装证据明确指向 {other}。请核对 {owner} 本人穿着该服装的原文。'})
                continue
        key=design_key(row)
        if key:
            duplicate=designs.setdefault((owner,key),aid)
            if duplicate!=aid:
                issues.append({'code':'WARDROBE_REUSE','asset_id':aid,'person_ref':owner,
                               'related_asset_id':duplicate,'message':f'{aid}：本人同款造型已存在，请沿用 {duplicate}。'})
                continue
        refs=(_source_scene_refs(row,fields,people[owner],blocks)
              if scene_repair and not base_only and owner in people and (not slot or explicit) else [])
        if refs:
            facts=[str(blocks[e][k].get('text') or '') for e,k in (ref.split(':',1) for ref in refs)]
            from .scene_evidence import disguise_design,source_scene_reasons
            reasons=source_scene_reasons(people[owner],refs,blocks,historical)
            supported=any(reason!='performer' or (explicit and disguise_design(row))
                          for reason in reasons.values())
            if explicit and phase_proofs and aid in phase_proofs:
                # Only the local, source-checked phase plan can supply a proof.
                # Never read this field from a provider response.
                supported=phase_proofs[aid].matches(row,refs)
            if used[owner]>1 and not supported:
                detail=('穿脱外层或衣物状态沿用本人的原造型，在本场记录变化。' if any(state_change(t) for t in facts)
                        else '已有本人造型，另建本场服装须引用明确着装、本人乔装、旧照或闪回的动作或闪回标题。')
                issues.append({'code':'WARDROBE_REUSE','asset_id':aid,'person_ref':owner,
                               'message':f'{aid}：{detail}'})
                continue
            if slot and (owner,slot) in event_ids and not distinct_variant(
                    row,by_id[event_ids[owner,slot]],slot,blocks):
                issues.append({'code':'WARDROBE_REUSE','asset_id':aid,'person_ref':owner,
                    'related_asset_id':event_ids[owner,slot],
                    'message':f'{aid}：已有同类服装 {event_ids[owner,slot]}，原稿未指明另一款。'})
                continue
            fields['look_slot']=SOURCE_SCENE_LOOK
            usage=fields.get('usage_rules') or {}
            fields['usage_rules']={**usage,'phases':['source_scene'],
                'episode_ids':list(dict.fromkeys(ref.split(':',1)[0] for ref in refs)),
                'evidence_paragraph_ids':refs}
            row['definition']=fields
            if slot:event_ids.setdefault((owner,slot),aid)
            scoped_looks.append({'code':'source_scene_look','asset_id':aid,'source_refs':refs})
            continue
        is_special = _personal_special(people.get(owner),row)
        problem=None
        problem_details={}
        if explicit and slot:
            problem=f'{EVENT_LOOKS[slot][0]}按已有类别和额度复用或新增。'
        elif explicit:
            problem='本场专用造型须在场次补缺中引用对应画面的动作或闪回标题。'
        elif base_only and is_special and used[owner]==1 and _only_event_reference(people.get(owner),row,blocks):
            continue
        elif base_only and is_special:
            problem='本批只接受基础日常装；特殊装交给全剧服装阶段。'
        elif is_special:
            if not slot:
                problem='明确的其他特殊装使用SOURCE_SCENE并提供原文穿着依据。'
            elif (owner,slot) in event_ids:
                problem_details['related_asset_id']=event_ids[owner,slot]
                problem=f'同一角色的{EVENT_LOOKS[slot][0]}已有 {event_ids[owner,slot]}，沿用其编号。'
            elif not _event_evidence(row,slot,blocks):
                problem=f'{EVENT_LOOKS[slot][0]}须有该角色实际使用这套服装的原稿场次依据。'
            else:
                event_ids[owner,slot]=aid
        else:
            if owner in people and not one_form(people[owner]):
                limit=1 if base_only else 3 if tier=='LEAD' else cap
                if limit and daily[owner]>=limit:
                    problem_details['limit']=limit
                    problem=f'角色的日常装已达到 {limit} 套，沿用已有日常装。'
            daily[owner]+=1
        if problem:
            issues.append({'code':'WARDROBE_QUOTA','asset_id':aid,'person_ref':owner,'message':aid+'：'+problem,**problem_details})
    if issues:
        raise CatalogValidationError('wardrobe_quota',issues,'targeted_repair')
    return scoped_looks


def project_proven_english_aliases(catalog,sources):
    # A first token alone is not proof. Require direct character evidence at
    # the exact dialogue turn and globally unambiguous full name ownership.
    blocks=_source_blocks(sources); names=defaultdict(set); candidates=defaultdict(set)
    for asset in catalog:
        if asset.get('asset_type')!='CHARACTER':continue
        aid=asset['asset_id']
        for name in _person_names(asset):names[name].add(aid)
        for label in (asset.get('name'),definition(asset).get('source_name')):
            label=str(label or '').strip()
            if re.fullmatch(r"[A-Za-z][A-Za-z'-]+(?: [A-Za-z][A-Za-z'-]+)+",label):
                candidates[label.split()[0].casefold()].add(aid)
    audit=[]
    for asset in catalog:
        if asset.get('asset_type')!='CHARACTER':continue
        aid=asset['asset_id']
        for ref in _evidence(asset,blocks):
            ep,pid=ref.split(':',1)
            row=blocks[ep][pid];speaker=str(row.get('speaker') or '').strip()
            key=speaker.casefold()
            if (row.get('kind')!='dialogue' or row.get('analysis_only') or block_voice_source(row)==DEVICE_VOICE
                    or not re.fullmatch(r"[A-Za-z][A-Za-z'-]+",speaker)
                    or candidates[key]!={aid} or names[key]):
                continue
            d=asset.setdefault('definition',{});old=d.get('aliases')
            if old is not None and not isinstance(old,list):continue
            d['aliases']=[*(old or []),speaker]
            names[key].add(aid)
            audit.append({'code':'source_verified_english_speaker_alias','asset_id':aid,'source_ref':ref,'alias':speaker})
    return audit


def targets(catalog):
    looks=defaultdict(list)
    for look in catalog:
        if look.get('asset_type')=='LOOK':looks[look.get('parent_asset_id')].append(look)
    return [row for row in catalog if row.get('asset_type')=='CHARACTER'
            and definition(row).get('lead_role') in LEAD_ROLES
            and not one_form(row)
            and (looks[row['asset_id']] or definition(row).get('visual_reference_required') is True)]


def pending(frozen, episode_ids, sources=None):
    if (frozen.get('daily_wardrobe_policy')!=FINAL_MODE or frozen.get('daily_wardrobe_final')==FINAL_MODE
            or not episode_ids or set(episode_ids)!=set(frozen.get('source_versions',{}))):
        return False
    leads=targets(frozen['catalog'])
    if leads:return True
    people=_event_people(frozen['catalog'],leads)
    if not people:
        return False
    if sources is None:return True
    sources=sources() if callable(sources) else sources
    return bool(_event_scenes(sources,people)[0] or wardrobe_leads.candidates(frozen['catalog'],sources,leads,one_form))


def _event_people(catalog, leads):
    ids = {person['asset_id'] for person in leads}
    daily_owners = {row.get('parent_asset_id') for row in catalog
                    if row.get('asset_type') == 'LOOK' and not special(row)}
    return [row for row in catalog if row.get('asset_type')=='CHARACTER'
            and (row['asset_id'] in ids or (
                row['asset_id'] in daily_owners and not one_form(row)
                and not definition(row).get('crowd_reference') and not definition(row).get('group_visual_policy')
                and definition(row).get('role_tier') in ('IMPORTANT','ORDINARY','LEAD')))]


_PORTRAIT_CLOTHING = re.compile(
    r'校服|制服|工装|婚服|礼服|外套|西装|长衫|大衣|风衣|衬衫|旗袍|连衣裙|羽绒服|'
    r'\b(?:uniform|jacket|suit|dress|gown|coat|robe|shirt)\b', re.I)
_NON_WEAR = re.compile(
    r'换上(?:了)?(?:一[副种个张])?[^，。；！？\n]{0,10}(?:笑脸|笑容|面孔|嘴脸|表情|口气|语气|神情)|'
    r'穿过|穿行|穿梭|穿越|穿透|穿帮|穿插')
_HANDLED = re.compile(
    r'换下的|脱下的|递给|攥着|捧着|熨烫|拿着|提着|手里拿|手持|挂在|挂着|'
    r'\b(?:holds?|holding|hands? over|hangs?|folds?|irons?)\b', re.I)


def _wear_cue(text):
    # Preserve the original action in the script. A screen, a picture or a
    # remembered detail alone is not a request for another outfit.
    return bool(WEARING.search(_NON_WEAR.sub('',text)) or (_HISTORICAL_IMAGE.search(text)
                and _PORTRAIT_CLOTHING.search(text) and not state_change(text)))


def _event_scenes(sources, people=()):
    from .scene_evidence import performers
    by_ref = {}
    hints = []
    for episode, blocks in _source_blocks(sources).items():
        scene = None
        for pid, block in blocks.items():
            ref = episode+':'+pid
            if scene is None or block.get('kind')=='scene':
                scene = {'scene_ref':ref, 'candidates':[]}
                hints.append(scene)
                heading=block.get('text','') if block.get('kind')=='scene' else ''
            by_ref[ref] = scene['scene_ref']
            if block.get('analysis_only') or block.get('uncertain') or block.get('kind') not in ('scene','action'):
                continue
            text = str(block.get('text') or '')
            # A venue label alone is not a new outfit. An event in the same
            # heading, and all explicit dressing actions, remain discoverable.
            cue_text=re.sub(r'宴会厅|宴会场地|\bbanquet hall\b','',text,flags=re.I)
            slots = [slot for slot, (_, pattern) in EVENT_LOOKS.items() if pattern.search(cue_text)]
            if block['kind']=='action':
                if _wear_cue(text):
                    if ('SPECIAL_BANQUET' not in slots and EVENT_LOOKS['SPECIAL_BANQUET'][1].search(heading)
                            and re.search(r'礼服|\b(?:tuxedo|formal gown)\b',text,re.I)):
                        slots.extend(['SPECIAL_BANQUET',SOURCE_SCENE_LOOK])
                    if (not slots or DISTINCT.search(text)) and SOURCE_SCENE_LOOK not in slots:
                        slots.append(SOURCE_SCENE_LOOK)
                elif _HANDLED.search(text) and not on_body(text):
                    # An off-body prop cannot by itself establish its holder's
                    # outfit. Other appearance cues in this scene still apply.
                    slots=[]
            performers_here=performers(people,text) if people and block['kind']=='action' else {}
            if performers_here and SOURCE_SCENE_LOOK not in slots:
                slots.append(SOURCE_SCENE_LOOK)
            if slots:
                cue={'source_ref':ref,'possible_look_slots':slots}
                if performers_here:cue['performers']=performers_here
                scene['candidates'].append(cue)
    return [scene for scene in hints if scene['candidates']], by_ref


def _wardrobe_names(people):
    aliases=defaultdict(set)
    short=defaultdict(set)
    for person in people:
        for name in _person_names(person):
            aliases[name].add(person['asset_id'])
            if re.fullmatch(r"[a-z][a-z'-]+(?: [a-z'-]+)+",name):
                short[name.split()[0]].add(person['asset_id'])
    for name,ids in short.items():
        if len(ids)==1 and name not in aliases:aliases[name]=ids
    if not aliases:
        return {},None
    pattern=re.compile('|'.join((r'(?<![a-z])'+re.escape(n)+r'(?![a-z])' if n.isascii() else re.escape(n))
                               for n in sorted(aliases,key=lambda n:(-len(n),n))),re.I)
    return aliases,pattern


_WEAR_AFTER_NAME=re.compile(r'\s*[（(]?\s*(?:仍然|已经|早已|正|还|仍|又|已)?\s*(?:身穿|穿着|穿上|换上|换好|一袭|身着|'
                            r'一身(?=[^，。！？；\n]{0,12}(?:服|衣|裙|袍|衫|裤|装|袄|外套|马甲))|裹着|披着|穿一|wears?\b|wore\b|is wearing\b)',re.I)
_WEAR_BEFORE_NAME=re.compile(r'(?:身穿|穿着|穿|身着|一袭|裹着|披着|破衣烂衫)[^，。！？；\n]{0,26}的\s*$')


def _other_explicit_wearer(look,slot,blocks,aliases,pattern):
    """Only challenge one cited affirmative action explicitly dressing a different named person."""
    from .catalog_scope_evidence import contextual_role
    refs=_evidence(look,blocks)
    if not pattern or len(refs)!=1:return None
    eid,pid=refs[0].split(':',1)
    block=blocks[eid][pid]
    if block.get('kind')!='action' or block.get('analysis_only') or block.get('uncertain'):return None
    text=str(block.get('text') or '').strip().lstrip('△▲※ ').casefold()
    clauses=re.split(r'[。！？；，,;.!?\n]+',text)
    first=clauses[0]
    named=pattern.match(first)
    if not named or len(aliases[named[0]])!=1 or contextual_role(named[0]):return None
    owner=next(iter(aliases[named[0]]))
    if owner==look.get('parent_asset_id'):return None
    worn=_WEAR_AFTER_NAME.match(first,named.end())
    if not worn:return None
    garment=re.sub(r'^(?:了|一[件身袭套条]|那件|a |an |the )*','',first[worn.end():].strip()).strip()
    design=str(definition(look).get('wardrobe_base') or '').strip().casefold()
    # Full garment match avoids reading an event mentioned later in a sentence.
    if not garment or not (garment==design or (slot in EVENT_LOOKS and EVENT_LOOKS[slot][1].fullmatch(garment))):
        return None
    # A second dressing action, garment mention, or comparative clause
    # can independently support the proposed owner. Leave it to the model.
    rest='，'.join(clauses[1:])
    if (wearing(rest) or garment in rest or state_change(rest) or re.search(
            r'一样|相同|同样|同款|也是|亦然|同装|同服|也如此|\b(?:same|too|likewise|also)\b',rest,re.I)):
        return None
    return owner



# A coordinated subject shares the *following* wardrobe predicate. A
# bystander, a possessor, or an earlier independent action never shares it.
_COORDINATE_WEARER = re.compile(r'\s*(?:和|与|及|以及|同|、|&|and)\s*', re.I)
_SHARED_WEAR = re.compile(r'\s*(?:两人|二人|三人|双方|他们|她们)?\s*(?:均|皆|都|各自|分别|一同|同时|both\b|each\b|all\b)?\s*(?:are\s+wearing\b|were\s+wearing\b|身穿|穿着|穿上|换上|换好|身着|戴着|披着|穿一|wears?\b|wore\b)',re.I)

def _clothing_subject_names(people):
    aliases,pattern=_wardrobe_names(people)
    # A linked animal form can cite the same source name as the human.
    # A plain human name alone cannot evidence dress for its animal form.
    for row in people:
        fields=definition(row)
        parent=fields.get('source_character_ref')
        if not parent or str(fields.get('visual_form','')).casefold() not in ('wolf','beast','animal','兽形','狼形'):continue
        source=str(fields.get('source_name') or '').strip().casefold()
        if source and row['asset_id'] in aliases.get(source,()):
            aliases[source].discard(row['asset_id'])
            aliases[source].add(parent)
    return aliases,pattern


def _explicit_wearers(text, aliases, pattern):
    """Limit event options to the people named by each clothing predicate."""
    wearers=set()
    hits=list(pattern.finditer(text.casefold()))
    for i,hit in enumerate(hits):
        if _WEAR_AFTER_NAME.match(text,hit.end()) or _WEAR_BEFORE_NAME.search(text[:hit.start()]):
            wearers.update(aliases.get(hit[0],()))
        if not i or not _SHARED_WEAR.match(text,hit.end()):continue
        j=i
        while j and _COORDINATE_WEARER.fullmatch(text[hits[j-1].end():hits[j].start()]):
            j-=1
        if j<i:
            for member in hits[j:i+1]:wearers.update(aliases.get(member[0],()))
    return wearers

def _event_options(candidates, blocks, people, *, per_cue=None):
    """Suggest slots from each cue, never from every person in the series."""
    aliases,pattern=_clothing_subject_names(people)
    if pattern is None:return {}
    owners={row['asset_id'] for row in people}
    def mentions(text):
        return {aid for m in pattern.finditer(text.casefold()) for aid in aliases.get(m[0],())}
    cast=defaultdict(set)
    roster=defaultdict(set)
    speakers=defaultdict(set)
    previous_voice={}
    for eid,rows in blocks.items():
        scene=None
        voice=set()
        for pid,row in rows.items():
            if scene is None or row.get('kind')=='scene':
                scene=eid+':'+pid
                voice=set()
            if row.get('analysis_only') or row.get('uncertain'):continue
            text=row.get('text') or ''
            if row['kind']=='action':
                cast[scene].update(mentions(text))
                if voice:previous_voice[eid+':'+pid]=voice
                voice=set()
            elif row['kind']=='dialogue':
                voice=mentions(row.get('speaker') or '')
                speakers[scene].update(voice)
            elif row['kind'] in ('cast','characters') or (row['kind']=='context' and re.match(
                     r'^\s*(?:人物|角色|出场人物|出场角色|cast|characters)\s*[:：]',text,re.I)):
                roster[scene].update(mentions(text))
    options=defaultdict(lambda:defaultdict(set))
    style_evidence=defaultdict(lambda:defaultdict(set))
    for scene in candidates:
        key=scene['scene_ref']
        for cue in scene['candidates']:
            eid,pid=cue['source_ref'].split(':',1)
            text=blocks[eid][pid].get('text') or ''
            # Someone looking at, accompanying or helping the wearer is not
            # evidence for buying a second copy of the same clothes.
            wearers=_explicit_wearers(text,aliases,pattern)
            scoped=roster[key] or cast[key] or speakers[key]
            # For a garment on somebody else's body, the actor named in
            # this sentence may be the only person *not* wearing the garment.
            if not wearers and (body:=on_body(text)) and any(k in EVENT_LOOKS for k in cue['possible_look_slots']):
                before=text[:body.start()].rstrip()
                possessors={aid for n,ids in aliases.items()
                            if before.casefold().removesuffix('的').endswith(n) for aid in ids}
                # Prefer a named possessor. After a speaker's turn, an
                # explicit third-person interaction can point back to that
                # speaker. It only opens a choice, never assigns an outfit.
                spoken=previous_voice.get(cue['source_ref'],set()) & scoped & cast[key]
                if (len(spoken)!=1 or spoken & mentions(text) or not
                        (before.endswith(('他','她','他的','她的')) or re.search(r'\b(?:his|her|their)\b',body[0],re.I))):
                    spoken=set()
                wearers=possessors or spoken or scoped
            relevant=wearers or mentions(text) or scoped
            if not wearers and re.search(r'看到|看见|注视|望着|盯着|远处|一名|几名|[男女]子|身影',text):
                relevant=relevant|scoped
            if blocks[eid][pid]['kind']=='scene':
                relevant=relevant|scoped
            # The imitated person is not an additional wearer. Keep separately
            # established clothing predicates on the same line independent.
            performer_ids=set(cue.get('performers',{}))
            if performer_ids:relevant=performer_ids | wearers
            relevant=relevant & owners
            if per_cue is not None:per_cue[cue['source_ref']]=set(relevant)
            for slot in cue['possible_look_slots']:
                features=variant_features(text,slot) if slot in EVENT_LOOKS else ()
                for aid in (performer_ids if performer_ids and slot==SOURCE_SCENE_LOOK else relevant):
                    options[aid][slot].add(key)
                    for axis,values in enumerate(features):
                        if not values:continue
                        old=style_evidence[aid,slot][axis]
                        if old and old.isdisjoint(values):
                            options[aid][SOURCE_SCENE_LOOK].add(key)
                        old.update(values)
    return options


def request(frozen,sources):
    from .catalog_contract import COMPACT_SCHEMA, COMPACT_CONTRACT, COMPACT_INSTRUCTIONS, FROZEN_STATUS_POLICY, require_frozen_status
    lead=targets(frozen['catalog'])
    event_people = _event_people(frozen['catalog'],lead)
    nominees=wardrobe_leads.candidates(frozen['catalog'],sources,lead,one_form)
    owners=[row['asset_id'] for row in lead]
    eligible_owners=[*owners,*nominees]
    looks=[row for row in frozen['catalog'] if row.get('asset_type')=='LOOK' and row.get('parent_asset_id') in eligible_owners
           and not special(row)]
    used_ids = {row['asset_id'] for row in frozen['catalog']}
    def reserve(aid, slot):
        stem = f"LOOK_{aid}_{slot}"
        key = stem
        suffix = 1
        while key in used_ids:
            suffix += 1
            key = f"{stem}_{suffix}"
        used_ids.add(key)
        return key

    new_ids = {(aid, stage):reserve(aid,'DAILY_'+stage) for aid in eligible_owners for stage in STAGES}
    candidates, _ = _event_scenes(sources,event_people)
    budget=inventory(frozen['catalog'],with_designs=True)
    blocks=_source_blocks(sources)
    per_cue={}
    options=_event_options(candidates,blocks,event_people,per_cue=per_cue)
    for candidate in candidates:
        for cue in candidate['candidates']:
            cue['possible_wearers']=sorted(per_cue.get(cue['source_ref'],()))
    events=[]
    for person in event_people:
        aid=person['asset_id']
        room=budget[aid]['remaining']
        choices=options.get(aid,{})
        types=[slot for slot in choices if slot!=SOURCE_SCENE_LOOK]
        types.extend([SOURCE_SCENE_LOOK]*len(choices.get(SOURCE_SCENE_LOOK,())))
        for i,slot in enumerate(types):
            if room is not None and i>=room:
                if aid not in nominees:break
                # Additional options activate only for a confirmed lead.
                nominees[aid].setdefault('extra_slots_if_lead',[]).append(
                    {'person_ref':aid,'look_slot':slot,'asset_id':reserve(aid,slot)})
                continue
            row={'person_ref':aid,'look_slot':slot,'asset_id':reserve(aid,slot)}
            if room is not None and len(types)>room and len(choices)>1:
                row['allowed_look_slots']=list(choices)
            events.append(row)
    new=copy_data(COMPACT_SCHEMA['properties']['new_assets'])
    choices=new['items'].get('anyOf', [new['items']])
    look=next(row for row in choices if {'type':'string','enum':['LOOK']} in row['properties']['asset_type'].get('anyOf',[]))
    contingent=[x for n in nominees.values() for x in n.get('extra_slots_if_lead',())]
    reserved = [*new_ids.values(), *(row['asset_id'] for row in events+contingent)]
    if reserved:
        look['properties']['asset_id'] = {'type':'string','enum':reserved}
    new['items']=look
    # Only one candidate can fill each unassigned lead role. The base
    # already owned by a lead counts toward the three daily designs.
    owned=Counter(x['parent_asset_id'] for x in looks)
    def daily_needed(aid):return max(0,len(STAGES)-owned[aid])
    extra=sum(max((daily_needed(aid)+len(row.get('extra_slots_if_lead',()))
                   for aid,row in nominees.items() if role in row['eligible_roles']),default=0)
              for role in LEAD_ROLES)
    new['maxItems']=min(len(reserved),len(events)+sum(map(daily_needed,owners))+extra)
    variants = []
    for aid in eligible_owners:
        eligible = [row['asset_id'] for row in looks if row['parent_asset_id'] == aid]
        variants.append({'type':'object','additionalProperties':False,'required':['person_ref',*STAGES],
                         'properties':{'person_ref':{'type':'string','enum':[aid]},
                         **{stage:{'type':'string','enum':[*eligible,new_ids[aid,stage]]} for stage in STAGES}}})
    assignment = ({'anyOf':variants} if len(variants)>1 else variants[0] if variants else
                  {'type':'object','additionalProperties':False,'properties':{},'required':[]})
    # The LOOK item still refers to compact catalog components. Keep the
    # root definitions when narrowing the original catalog envelope.
    schema={'type':'object','additionalProperties':False,'required':['assignments','new_assets'],
            'properties':{'assignments':{'type':'array','items':assignment,'minItems':len(owners),'maxItems':len(owners)},'new_assets':new},
            '$defs':copy_data(COMPACT_SCHEMA['$defs'])}
    scene_ids = [row['scene_ref'] for row in candidates]
    stage_start={'anyOf':[{'type':'string','enum':[row['episode_id'] for row in sources]}, {'type':'null'}]}
    for variant in variants:
        variant['properties'].update(MIDDLE_START=stage_start,LATE_START=stage_start)
        variant['required'].extend(('MIDDLE_START','LATE_START'))
    fields = {'scene_ref':{'type':'string'}, 'look_refs':{'type':'array','items':{'type':'string'}},
              'note':{'type':'string'}}
    if scene_ids:
        fields['scene_ref']['enum']=scene_ids
    schema['properties']['event_scene_reviews']={'type':'array','minItems':len(scene_ids),'maxItems':len(scene_ids),
        'items':{'type':'object','additionalProperties':False,'required':list(fields),'properties':fields}}
    schema['required'].append('event_scene_reviews')
    require_frozen_status(schema)
    result={'catalog_wardrobe_finalize':FINAL_MODE,'catalog_wire_contract':COMPACT_CONTRACT,
            'catalog_frozen_status_policy':FROZEN_STATUS_POLICY,
            'system':('全剧基础资产批次已汇总。本次处理服装。成年男女主按实际剧情安排前、中、后三套日常装，不按集数机械三等分。'
                      'assignments每人一条，EARLY、MIDDLE、LATE是三个不同的LOOK编号。优先复用归属本人且外观适合该阶段的旧编号；'
                      '只为确实没有合适既有造型的阶段新增LOOK。已登记的特殊装继续沿用，日常槽只填日常造型。'
                      '沿用原人物编号和声音，不改旧造型设计、剧情或原对白。新日常装look_slot填写DAILY_EARLY、DAILY_MIDDLE或DAILY_LATE。'
                      '新造型要引用全剧已提供的真实段落作为人物或该阶段的设计依据，格式EP001:P000001。可以是与原稿相符的设计建议，不当作原文明确换装。'
                      '原稿没有明确穿着集数时留空episode_ids；已有实际穿着范围保留。不输出其他资产、场次关系或existing_updates。'
                      'existing_lead_looks已排除特殊装，每个人只可用本人不同的适用日常LOOK。'
                      '可选的新编号在new_daily_slots，每个编号只可给该人的对应阶段。选了新编号就必须在new_assets提交一套有原文证据的设计。'
                      '如果当前仅有0或1套适用日常装，另外的不同阶段必须设计新日常装，不能重复使用旧编号来占位。'
                      'confirmed_sources的原文段落、标题、对白和编号用于核对剧情与穿着。新增条目definition_status用LOCKED。'
                      +COMPACT_INSTRUCTIONS.split('根对象只含')[0]),
            'catalog_validation_sources':sources,
            'payload':{'confirmed_sources':sources,
                       'new_daily_slots':[{ 'person_ref':aid, 'stage':stage, 'asset_id':aid_ref,
                                            **({'only_if_lead':True} if aid in nominees else {})}
                                          for (aid,stage),aid_ref in new_ids.items()],'lead_characters':[{'asset_id':x['asset_id'],'name':x['name'],
                       'source_name':definition(x).get('source_name'),'evidence':x.get('evidence',[])} for x in lead],
                      'existing_lead_looks':[{'asset_id':x['asset_id'],'parent_asset_id':x['parent_asset_id'],'name':x['name'],
                       'special':special(x),'definition':{k:v for k,v in definition(x).items() if k in ('look_slot','look_kind','wardrobe_base','color','usage_rules')}}
                      for x in looks],
                      'reserved_asset_ids':[x['asset_id'] for x in frozen['catalog'] if x.get('asset_type')=='LOOK'],
                      'catalog_sha256':frozen['catalog_sha256']},
            'response_format':{'type':'json_schema','json_schema':{'name':'r52_catalog_wardrobe_final_'+STAGED_WIRE_VERSION,'strict':True,'schema':schema}}}
    from .text_rules import ASSET_WARDROBE_RULE
    from .uniform_visual_rules import SETTING_ZH
    result['system']+=SETTING_ZH
    result['catalog_wardrobe_stages']=STAGED_WARDROBE
    result['system']+=(
        '\n每位主角给出MIDDLE_START和LATE_START，填普通日常戏实际进入该阶段的首集编号。根据剧情处境的变化及场标题判断，不机械三等分。对应阶段未发生可填null。'
        '这两个编号是普通日常装的默认边界。不要用只在闪回、宴会或婚礼出现的造型填当前剧情的日常槽。原文明示衣着、特殊场景、回忆和跨场连续动作仍按原稿。'
        '\n已经建立的配角日常装按原编号保留。全剧检查所有角色明确穿着的特殊装。'
        + ASSET_WARDROBE_RULE +
        '日常装的usage_rules.special_trigger填null。换装前后的适用范围写在start_event、end_event，备注不决定衣着类别。'
        '先按人物合并同款并选本人已有图，再安排三阶段日常装。原文着装能用这三套表现时，直接计入对应日常阶段。'
        '确需另列的特殊装用new_event_slots的本人编号，有allowed_look_slots时在其中选一个类别，否则用所列look_slot。'
        '填确切look_slot、已核实的穿着集和各场应使用同款时的原文段落。'
        '服装广告、口头提及、试探和场地名本身不确定穿着；根据出镜人、动作和相邻场次核实。'
        'event_scene_candidates仅定位待核对场次。event_scene_reviews逐场给出scene_ref、look_refs和简短note；'
        '列的是此场确实使用的特殊装编号，未涉及或衣着保留为场次细节时填空数组并简述原因。'
        '每个look_refs须有该人物在该场的真实段落编号写到所选造型的evidence，连续场可引用穿衣人当场出镜的动作。'
        '同一人多次确实穿同款时可多场关联；确有两套不同衣着时保留各自原稿内容，不将它们写成同一款。'
        '新增特殊装至少关联一个有证据的候选场次；证据不足时在note记下依据。'
        'wardrobe_inventory按全剧统计，先看本人已有编号和款式。所有预留编号仅供选择，不需用完。'
        '配角只在remaining内新增，超过上限时选对剧情最关键的款式，其他变化用场次细节表达。')
    result['system']+=wardrobe_leads.attach(result['payload'],schema,nominees)
    result['system']+='只交付含'+ '、'.join(schema['required'])+'的单个JSON对象。'
    active_owners={x['person_ref'] for x in events}|set(eligible_owners)
    result['payload'].update(
        event_scene_candidates=candidates,
        wardrobe_inventory={aid:budget[aid] for aid in sorted(active_owners)},
        event_characters=[{'person_ref':row['asset_id'],'name':row['name'],
                           'role_tier':definition(row).get('role_tier')} for row in event_people if row['asset_id'] in active_owners],
        new_event_slots=events,
        existing_event_looks=existing_events(frozen['catalog']))
    return result


def _accept_event_reviews(original, reviews, sources, catalog, added):
    payload = original['payload']
    expected = {row['scene_ref'] for row in payload['event_scene_candidates']}
    allowed = set(added)|{row['asset_id'] for row in payload['existing_event_looks']}
    _, scene_for = _event_scenes(sources)
    blocks = _source_blocks(sources)
    evidence_scenes = {aid:{scene_for[ref] for ref in _evidence(catalog[aid],blocks)} for aid in allowed}
    seen = set()
    referenced = set()
    issues=[]
    if not isinstance(reviews,list):
        raise ValueError('特殊装场次复核必须返回数组。')
    for row in reviews:
        if not isinstance(row,dict) or set(row)!={'scene_ref','look_refs','note'}:
            raise ValueError('特殊装场次复核必须包含scene_ref、look_refs和note。')
        scene, refs, note = row['scene_ref'],row['look_refs'],row['note']
        if not isinstance(scene,str) or scene not in expected or scene in seen:
            raise ValueError('特殊装场次编号不在待核对范围或重复。')
        if not isinstance(note,str) or not note.strip() or not isinstance(refs,list):
            raise ValueError('特殊装场次复核须填写判定说明及适用LOOK编号。')
        selected=set()
        for ref in refs:
            if not isinstance(ref,str) or ref not in allowed or ref in selected or scene not in evidence_scenes[ref]:
                label=ref if isinstance(ref,str) and ref in allowed else '未授权编号'
                issues.append({'code':'WARDROBE_EVIDENCE','scene_ref':scene,'asset_id':label,
                           'person_ref':catalog.get(label,{}).get('parent_asset_id'),
                           'message':f'{scene} {label} 特殊装编号缺少该服装在本场适用的原文依据，或编号重复。'})
                continue
            selected.add(ref)
        seen.add(scene)
        referenced.update(selected)
    if issues:
        from .catalog_task_contract import CatalogValidationError
        raise CatalogValidationError('wardrobe_scenes',issues,'targeted_repair')
    if seen!=expected or not set(added)<=referenced:
        raise ValueError('未核对所有候选场次，或新增特殊装没有关联到已核实的场次。')
    return [{'scene_ref':row['scene_ref'],'look_refs':list(row['look_refs']),'note':row['note'].strip()} for row in reviews]


def accept(original,frozen,obj):
    from .catalog_contract import decode_catalog, validate_frozen_status
    from .catalog_evidence import normalize_catalog_evidence
    from .planning_batches import apply_catalog_delta, freeze_catalog
    sources=original.get('catalog_validation_sources',original['payload']['confirmed_sources'])
    if (original['payload']['catalog_sha256']!=frozen['catalog_sha256']
            or {s['episode_id']:s['locked_version'] for s in sources}!=frozen['source_versions']):
        raise ValueError('造型收口的全剧版本已变化。')
    # Old envelopes did not ask for an event list. Only adapt that wire shape;
    # the same ownership, evidence, quota and stage rules apply to every receipt.
    fields={'assignments','new_assets','event_scene_reviews'}
    if ('event_scene_candidates' not in original['payload'] and isinstance(obj,dict)
            and set(obj)=={'assignments','new_assets'}):
        obj={**obj,'event_scene_reviews':[]}
        original={**original,'payload':{**original['payload'],'event_scene_candidates':[],'existing_event_looks':[]}}
    if original['payload'].get('lead_candidates'):fields.add('lead_review')
    if not isinstance(obj,dict) or set(obj)!=fields or not isinstance(obj['assignments'],list):
        if isinstance(obj,dict) and 'special_by_person' in obj:
            # An invalid wire response is retained verbatim. Report the exact
            # wearer and paragraph rather than a misleading envelope error.
            from .wardrobe_scene_slots import outgoing,decode
            try:
                decode(outgoing(original),obj)
            except (ValueError,TypeError,KeyError,AttributeError) as exc:
                raise ValueError('服装分配结果无法还原。'+str(exc)[:200]) from exc
        raise ValueError('全剧服装结果字段与本阶段请求不一致。')
    validate_frozen_status(original,obj['new_assets'])
    wire,repairs=decode_catalog({'new_assets':obj['new_assets'],'existing_updates':[]},original['catalog_wire_contract'])
    wire,notes,unresolved=normalize_catalog_evidence(wire,sources)
    if unresolved:raise ValueError('新造型引用了不在全剧输入中的原文段落。')
    blocks=_source_blocks(sources)
    promoted=wardrobe_leads.promotions(original,obj)
    prior=frozen['catalog']
    if promoted:
        prior=[{**row,'definition':{**definition(row),'role_tier':'LEAD','lead_role':promoted[row['asset_id']]}}
               if row['asset_id'] in promoted else row for row in prior]
    rows=wire['new_assets']; allowed={x['asset_id'] for x in targets(prior)}
    event_slots=wardrobe_leads.event_slots(original['payload'],promoted)
    reserved_events={row['asset_id']:row for row in event_slots}
    from .catalog_task_contract import CatalogValidationError
    specials=set()
    issues=[]
    for row in rows:
        aid, owner = row['asset_id'], row.get('parent_asset_id')
        if row.get('asset_type')!='LOOK' or not _evidence(row,blocks):
            issues.append({'code':'WARDROBE_EVIDENCE','asset_id':aid,'person_ref':owner,
                           'message':f'{aid}：服装收口只允许新增有原文依据的LOOK。'})
            continue
        if special(row):
            option=reserved_events.get(aid)
            if (not option or option['person_ref']!=owner or
                    definition(row).get('look_slot') not in option.get('allowed_look_slots',[option['look_slot']])):
                issues.append({'code':'WARDROBE_SLOT','asset_id':aid,'person_ref':owner,
                               'message':f'{aid}：新增特殊装必须使用预留的本人同类编号和类别。'})
                continue
            specials.add(aid)
        elif owner not in allowed:
            issues.append({'code':'WARDROBE_SLOT','asset_id':aid,'person_ref':owner,
                           'message':f'{aid}：本阶段新增日常装只用于主角的剧情阶段。'})
    if issues:
        raise CatalogValidationError('wardrobe_slots',issues,'targeted_repair')
    if specials:
        from .wardrobe_evidence import bridge_event_evidence
        _,scene_for=_event_scenes(sources)
        notes.extend(bridge_event_evidence([a for a in rows if a['asset_id'] in specials],
                     obj['event_scene_reviews'],prior,blocks,scene_for))
    if len(specials)>1:
        from .source_scene_wardrobe_reuse import combine_designs
        rows,changes=combine_designs(rows,blocks,specials,
            people={a['asset_id']:a for a in prior if a['asset_type']=='CHARACTER'})
        if changes:
            # The submitted reviews must cover the original slots before collapsing them.
            by_key={a['asset_id']:a for a in [*prior,*wire['new_assets']]}
            reviews=_accept_event_reviews(original,obj['event_scene_reviews'],sources,by_key,specials)
            for review in reviews:
                review['look_refs']=list(dict.fromkeys(changes[k]['canonical'] if k in changes else k for k in review['look_refs']))
            obj={**obj,'event_scene_reviews':reviews}
            wire={**wire,'new_assets':rows}
            specials.difference_update(changes)
            notes=[*notes,*changes.values()]
    from .catalog_scope_evidence import grounded_location_scopes
    prior,scope_notes=grounded_location_scopes(prior,blocks)
    notes.extend(scope_notes)
    merged=apply_catalog_delta(prior,wire,coverage_sources=sources,unified_contract=True)
    check_wardrobe(prior,merged,sources,scene_repair=True)
    by_id={x['asset_id']:x for x in merged}; added={row['asset_id'] for row in rows}-specials
    slots = {(row['person_ref'],row['stage']):row['asset_id']
             for row in original['payload'].get('new_daily_slots',[])}
    assignment_repairs = []
    seen=set(); used=set()
    phase_wire = original['response_format']['json_schema']['name'].endswith(('_v5','_v6','_v7'))
    episode_order = {source['episode_id']: idx for idx, source in enumerate(sources)}
    for item in obj['assignments']:
        supplied = set(item) if isinstance(item, dict) else set()
        phase_keys = {'MIDDLE_START','LATE_START'}
        if supplied - phase_keys != {'person_ref',*STAGES} or (supplied & phase_keys and not phase_keys <= supplied):
            raise ValueError('日常装需列出前、中、后三个阶段。')
        aid=item['person_ref']
        if not isinstance(aid,str) or aid not in allowed or aid in seen:
            raise ValueError('日常装分配归属不正确或重复。')
        seen.add(aid)
        starts = [sources[0]['episode_id'], item.get('MIDDLE_START'), item.get('LATE_START')]
        ordered = [episode_order.get(eid, -1) for eid in starts if isinstance(eid,str)]
        valid_starts = (all(value is None or isinstance(value,str) for value in starts)
                        and ordered == sorted(set(ordered)) and -1 not in ordered)
        if phase_wire and not valid_starts:
            assignment_repairs.append({'code':'daily_stage_start_unresolved','person_ref':aid})
        fingerprints=set()
        for stage, start in zip(STAGES, starts):
            ref=item[stage];look=by_id.get(ref) if isinstance(ref,str) else None
            if (not look or look['asset_type']!='LOOK' or look.get('parent_asset_id')!=aid or ref in used or special(look)):
                alt = slots.get((aid,stage))
                candidate = by_id.get(alt) if alt in added and alt not in used else None
                if not candidate or definition(candidate).get('look_slot') != 'DAILY_'+stage:
                    raise ValueError(f'{aid} 的 {stage} 必须使用本人不同的日常造型，不能用特殊装。')
                assignment_repairs.append({'code':'recover_explicit_daily_slot','person_ref':aid,
                                           'stage':stage,'original':ref,'asset_id':alt})
                ref,look = alt,candidate
            if ref in added and slots and slots.get((aid,stage)) != ref:
                raise ValueError('新日常装必须使用本阶段预留的编号。')
            used.add(ref)
            d=look.setdefault('definition',{})
            if ref in added and d.get('look_slot')!='DAILY_'+stage:
                raise ValueError('新增日常造型的阶段标记与阶段分配不一致。')
            signature=tuple(re.sub(r'[^\w]+','',str(d.get(k) or '')).casefold() for k in ('wardrobe_base','color'))
            if signature[0] and signature in fingerprints:
                raise ValueError(f'{aid} 三套日常装引用了重复服装设计。')
            fingerprints.add(signature)
            d['daily_story_stage']=stage
            if phase_wire:
                # Explicit null means the stage has no proven boundary. Never
                # resurrect a stale start from an older revision of this LOOK.
                d['daily_phase_start_episode']=start if valid_starts else None
            usage=d.setdefault('usage_rules',{})
            phases=usage.get('phases') or []
            usage['phases']=[x for x in phases if str(x).upper() not in STAGES]+[stage]
    if seen!=allowed or not added<=used:
        raise ValueError('日常装阶段分配未覆盖全部需出镜主角，或出现未使用的新增LOOK。')
    counts=Counter(row.get('parent_asset_id') for row in merged if row.get('asset_type')=='LOOK')
    for person in merged:
        if person.get('asset_type')=='CHARACTER' and 'wardrobe_look_count' in definition(person):
            person['definition']={**definition(person),'wardrobe_look_count':counts[person['asset_id']]}
    result=freeze_catalog(merged,sources)
    result.update({k:copy_data(v) for k,v in frozen.items() if k not in result and k!='coverage_review'})
    result.update(daily_wardrobe_final=FINAL_MODE,script_wardrobe_policy=SCRIPT_WARDROBE,
                  catalog_wardrobe_stages=STAGED_WARDROBE)
    if promoted:
        assignment_repairs.extend({'code':'series_lead_review','person_ref':aid,'lead_role':role,
            'reason':obj['lead_review'][role]['reason']} for aid,role in promoted.items())
    result['event_scene_reviews']=_accept_event_reviews(original,obj['event_scene_reviews'],sources,by_id,specials)
    return {'frozen':result,'technical_normalizations':notes+assignment_repairs+[{'code':'strict_presence_repair','path':x} for x in repairs]}
