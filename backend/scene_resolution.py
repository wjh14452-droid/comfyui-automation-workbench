"""Compile one set of per-gap instructions from frozen IDs and paragraphs.

Only mechanical choices can finish locally. Both paths pass through the normal
atomic catalog decoder and the reviewed scene patch before publication.
"""
from collections import Counter
import json

from .catalog_contract import encode_catalog
from .catalog_task_contract import look_evidence
from .missing_look import _source_blocks,definition,look_options
from .scene_evidence import (disguise_design,isolated_background,performers,
                             source_scene_reasons,neutral_location)

POLICY='scene_resolution_v1'

def event_index(sources,blocks,people):
    from .catalog_wardrobe import _event_scenes, _event_options, design_options, EVENT_LOOKS
    candidates,_=_event_scenes(sources,people)
    by_cue={}
    _event_options(candidates,blocks,people,per_cue=by_cue)
    event_refs={}
    for group in candidates:
        for cue in group['candidates']:
            ref=cue['source_ref']
            slots=[slot for slot in design_options(cue,blocks) if slot in EVENT_LOOKS]
            event_refs[ref]=(by_cue.get(ref,set()),slots)
    return event_refs


def look_rule(assets,owner,refs,blocks,historical,reuse,event_refs,can_create):
    from .outfit_policy import event_slot
    reasons=source_scene_reasons(assets[owner],refs,blocks,historical)
    # The same wearer set as whole-series planning, including bystanders
    # and coordinated subjects. Handling a prop is not a change of clothes.
    reasons={ref:reason for ref,reason in reasons.items()
             if reason!='wearing' or (ref in event_refs and owner in event_refs[ref][0])}
    existing={event_slot(assets[k]) for k in reuse}
    create={}
    if can_create:
        if not reuse:create['LOOK_A']=refs
        if reasons:create['SOURCE_SCENE']=list(reasons)
        for ref in refs:
            actors,slots=event_refs.get(ref,((),()))
            if owner not in actors:continue
            for slot in slots:
                if slot not in existing:create.setdefault(slot,[]).append(ref)
    return dict(reuse_ids=reuse,source_scene_refs=reasons,create_refs=create)


def issue(request,staging):
    from .catalog_wardrobe import _historical_scope_refs
    payload=request['payload']
    # Initial planning leaves its LOOK_A-only task in the *user* payload,
    # schema descriptions, and the replay prompt even after replacing system.
    # A scene repair has its own evidence, quota and permitted asset classes.
    payload.pop('zz_catalog_contract',None)
    guide=payload.get('field_guide') or {}
    guide.pop('definition_examples_are_shapes_only',None)
    # A historical job may still contain the joint-planning English policy.
    guide.pop('character_definition_rules',None)
    for key in ('catalog_update_slots','catalog_task_instruction','catalog_coverage_instruction',
                'catalog_new_location_instruction','catalog_initial_omitted_instructions'):
        request.pop(key,None)
    properties=request['response_format']['json_schema']['schema']['properties']
    properties['new_assets']['description']='只定义本次gap_results标为added的资产和必要依赖。'
    properties['existing_updates']['description']='只增补已发放写入许可且实际复用的编号。无新范围则为空。'
    catalog=staging['frozen']['catalog']
    assets={a['asset_id']:a for a in catalog}
    locations=[a for a in catalog if a.get('asset_type')=='LOCATION']
    options=look_options(catalog)
    scenes={(eid,s['scene_id']):s for b in staging.get('batches',())
            for eid,ep in (b.get('relationships') or {}).get('episodes',{}).items() for s in ep.get('scenes',())}
    blocks=_source_blocks(payload['confirmed_sources'])
    historical=_historical_scope_refs(blocks)
    targets=payload['gap_targets']
    counts=Counter((t['episode_id'],t['scene_id'],t['kind']) for t in targets)
    people=[a for a in catalog if a.get('asset_type')=='CHARACTER']
    event_refs=event_index(payload['confirmed_sources'],blocks,people) if any(
            t['kind']=='MISSING_LOOK' for t in targets) else {}
    request['scene_resolution_policy']=POLICY
    for t in targets:
        eid,sid,kind=t['episode_id'],t['scene_id'],t['kind']
        scene=scenes.get((eid,sid)) or {}
        if kind=='MISSING_LOCATION' and counts[eid,sid,kind]==1 and not request.get('catalog_gap_window'):
            rule=isolated_background(scene,t,blocks.get(eid,{}),locations)
            if rule:
                t['background']=rule
                # Do not present a carried real location as an approved candidate.
                request.setdefault('source_scene_location_refs',{})[t['gap_id']]=t['current_location_refs']
                t['current_location_refs']=list(rule['existing_ids'])
                t['description']='按该段独立拍摄的动作绑定中性背景，原稿未指定具体地点。'
                for item in payload.get('relationship_review_hints',()):
                    if item['episode_id']!=eid:continue
                    for row in item.get('source_linked_scenes',()):
                        if row['scene_id']==sid:
                            row.update(place='地点未指明',location_refs=list(rule['existing_ids']))
                            for person in row.get('people',()):person.pop('location_refs',None)
        elif kind=='MISSING_LOOK':
            owner=t.get('target_person_ref')
            if owner not in assets:continue
            stock=payload.get('wardrobe_inventory',{}).get(owner,{})
            t['look_rule']=look_rule(assets,owner,t['allowed_evidence_ids'],blocks,historical,
                                      options.get(owner,[]),event_refs,stock.get('remaining')!=0)
            reasons=t['look_rule']['source_scene_refs']
            # A replacement character/form can invalidate this identity. Keep
            # those multi-identity decisions together in the ordinary decoder.
            if counts[eid,sid,'MISSING_CHARACTER'] or counts[eid,sid,'MISSING_GROUP']:continue
            roles={}
            for ref,reason in reasons.items():
                if reason!='performer':continue
                text=blocks[eid][ref.split(':',1)[1]]['text']
                role=performers(people,text).get(owner)
                if role:roles.setdefault(role,[]).append(ref)
            if len(roles)==1 and owner in t['visible_without_look']:
                role,refs=next(iter(roles.items()))
                if set(refs).intersection(t['source_evidence_ids']):
                    # Issuance and enforce() must agree even when a historical
                    # title or a different outfit elsewhere also has evidence.
                    create={'SOURCE_SCENE':refs} if stock.get('remaining')!=0 else {}
                    t['look_rule'].update(disguise_as=role,performer_refs=refs,create_refs=create)


def restore_performer_evidence(request,delta,rows,prior):
    """Restore the same source trigger on standard, indexed and reduced replies."""
    from .scene_evidence import mark_disguise
    targets={t['gap_id']:t for t in request['payload']['gap_targets'] if (t.get('look_rule') or {}).get('disguise_as')}
    if not targets:return []
    additions={a['asset_id']:a for a in delta['new_assets'] if a.get('asset_type')=='LOOK'}
    names={a['asset_id']:a['name'] for a in prior if a.get('asset_type')=='CHARACTER'}
    notes=[]
    for row in rows:
        target=targets.get(row['gap_id'])
        ids=row.get('asset_ids')
        if (not target or row.get('outcome')!='added' or not isinstance(ids,list) or len(ids)!=1
                or not isinstance(ids[0],str) or ids[0] not in additions):continue
        a=additions[ids[0]]
        owner=target['target_person_ref']
        rule=target['look_rule']
        if (a.get('parent_asset_id')!=owner or owner not in names or disguise_design(a)
                or definition(a).get('look_slot')!='SOURCE_SCENE'):continue
        proof=row.get('evidence')
        refs={p.get('source_ref') for p in proof if isinstance(p,dict) and isinstance(p.get('source_ref'),str)} if isinstance(proof,list) else set()
        if not refs.intersection(rule['performer_refs'],look_evidence(a)):continue
        mark_disguise(a,names[owner],rule['disguise_as'])
        notes.append(dict(code='source_performer_trigger',person_ref=owner,asset_id=ids[0]))
    return notes


def enforce(target,state,ids,refs,assets,added):
    """Return a targeted diagnostic, leaving every other scene independent."""
    bg=target.get('background')
    if bg:
        existing=bg['existing_ids']
        if (len(ids)!=1 or not neutral_location(assets.get(ids[0],{}))
                or not set(refs).intersection(bg['action_refs'],look_evidence(assets[ids[0]]))
                or (existing and (ids!=existing or state!='reuse'))
                or (not existing and (ids[0] not in added or state!='added'))):
            return '独立画面必须关联本段中性背景并引用本段动作，不能沿用现实地点或跳过。'
    rule=target.get('look_rule') or {}
    if rule.get('performer_refs') and state=='added' and len(ids)==1:
        look=assets.get(ids[0],{})
        if (not disguise_design(look) or definition(look).get('look_slot')!='SOURCE_SCENE'
                or not look_evidence(look).intersection(rule['performer_refs'])
                or not set(refs).intersection(rule['performer_refs'])):
            return '本人乔装应引用本人动作段号，使用本人SOURCE_SCENE并注明乔装。'
    return None

def asset(aid,kind,name,target,refs,details):
    eid=target['episode_id']
    return dict(asset_id=aid,asset_type=kind,name=name,scope='GLOBAL',description=details['description'],
                definition_status='LOCKED',evidence=refs,
                **({'parent_asset_id':target['target_person_ref']} if kind=='LOOK' else {}),
                definition=dict(description_origin='design_suggestion',
                    usage_rules=dict(episode_ids=[eid],evidence_paragraph_ids=refs,phases=['source_scene']),**details))

def outcome(status,ids,refs,reason):
    return dict(outcome=status,asset_ids=ids,reason=reason,evidence=[{'source_ref':r} for r in refs])

def allocate(used,prefix):
    from .catalog_ownership import next_id
    aid=next_id(used,prefix)
    used.add(aid)
    return aid

def resolve(t,assets,stock,used):
    bg=t.get('background')
    if bg:
        refs=bg['action_refs']
        if bg['existing_ids']:
            return outcome('reuse',bg['existing_ids'],refs,'沿用本段已核实的独立背景。'),None
        aid=allocate(used,'LOC')
        label='闪回' if bg['layer']=='FLASHBACK' else '梦境'
        name=f"{label}背景·{t['episode_id']}·{refs[0].split(':',1)[1]}"
        new=asset(aid,'LOCATION',name,t,refs,{
            'description':f'本段{label}实际呈现的动作，地点未指明。',
            'design_suggestions':['以原稿动作所需空间为准，保持背景简洁、光向一致，不引入地标或归属信息。']})
        return outcome('added',[aid],refs,'独立画面有明确动作，使用本段专用中性背景。'),new
    rule=t.get('look_rule') or {}
    owner=t.get('target_person_ref')
    if not rule.get('disguise_as') or owner not in stock:return None
    who=assets[owner]
    if (definition(who).get('crowd_reference') or definition(who).get('group_visual_policy')
            or definition(who).get('visual_reference_required') is False):return None
    refs=rule['performer_refs']
    role=rule['disguise_as']
    owned=[assets[k] for k in rule['reuse_ids'] if assets[k].get('parent_asset_id')==owner]
    masks=[a for a in owned if disguise_design(a)]
    matches=[a['asset_id'] for a in masks if set(refs)&look_evidence(a)]
    if len(matches)==1:
        return outcome('reuse',matches,refs,'沿用本人同段已有乔装。'),None
    if masks or stock[owner].get('remaining')==0:return None
    aid=allocate(used,'LOOK')
    label=who.get('name') or owner
    name=f'{label}·乔装为{role}'
    new=asset(aid,'LOOK',name,t,refs,dict(look_slot='SOURCE_SCENE',character_name=label,
              wardrobe_base=f'乔装为{role}的场次服饰',
              description=f'{label}本人乔装为{role}，依本段明确扮相设计。服装轮廓和细节服从原稿的时代与身份。'))
    from .scene_evidence import mark_disguise
    mark_disguise(new,label,role)
    return outcome('added',[aid],refs,'原文明确本人乔装，保留原身份。'),new

def proposals(req,staging,used):
    """Prove independent facts once, retaining actor and same-scene dependencies."""
    frozen=staging['frozen']
    assets={a['asset_id']:a for a in frozen['catalog']}
    payload=req['payload']
    targets=payload['gap_targets']
    if (req.get('scene_resolution_policy')!=POLICY or req.get('catalog_gap_window')
            or req.get('catalog_costume_continuity')
            or any(t['kind'] not in ('MISSING_LOCATION','MISSING_LOOK')
                   or frozen['source_versions'].get(t['episode_id'])!=t['source_version'] for t in targets)):
        return {}
    # Two gaps for one wearer may require a single shared design. Decide
    # these together, never reserve the last slot twice across scenes.
    counts=Counter(t.get('target_person_ref') for t in targets if t['kind']=='MISSING_LOOK')
    result={}
    for t in targets:
        if t['kind']=='MISSING_LOOK' and counts[t.get('target_person_ref')]!=1:continue
        row=resolve(t,assets,payload.get('wardrobe_inventory') or {},used)
        if row:result[t['gap_id']]=row
    return result


def proposal_wire(req,items):
    additions=[new for _,new in items.values() if new]
    delta=encode_catalog(dict(new_assets=additions,existing_updates=[]),req['catalog_wire_contract'])
    return {**delta,'gap_results':{gid:row for gid,(row,_) in items.items()}}


def derive(job):
    from .continuous_text import POLICY as AUTO
    req=job.get('request') or {}
    snapshot=job.get('input_snapshot') or {}
    if (req.get('scene_resolution_policy')!=POLICY or not job.get('catalog_reconcile')
            or not job.get('request_id','').startswith('auto:') or snapshot.get('text_run_policy')!=AUTO
            or job.get('batch_retry_of') or req.get('local_scene_rows')):
        return None
    staging=snapshot['planning_staging']
    used={a['asset_id'] for a in staging['frozen']['catalog']}
    items=proposals(req,staging,used)
    if items and len(items)==len(req['payload']['gap_targets']):return proposal_wire(req,items)


def validated(engine,job):
    try:
        candidate=derive(job)
        if not candidate:return None
        raw=json.dumps(candidate,ensure_ascii=False,separators=(',',':'))
        parsed=engine._parse_result(dict(job,artifacts={}),raw)
        resolution=parsed['catalog_gap_resolution']
        expected=set(candidate['gap_results'])
        if (resolution['rejected'] or not expected.issubset(resolution['decisions'])
                or not all(t['scene_id'] in resolution['ready_scenes'].get(t['episode_id'],())
                           for t in job['request']['payload']['gap_targets'])):return None
        return dict(raw=raw,usage={},artifacts=dict(provider='local_verified_gaps',catalog_gap_ids=sorted(expected)))
    except (ValueError,KeyError,TypeError,AttributeError,IndexError):
        # Let the usual provider handle open design choices and legacy scopes.
        return None
