"""A narrowly approved costume-continuity reference, not a new source episode."""
import copy

from .catalog_scope_evidence import _person_names, person_anchor
from .missing_look import _evidence, definition


def valid_spec(spec):
    return (isinstance(spec,dict) and set(spec)=={'gap_id','person_ref','source_ref'}
            and all(isinstance(v,str) and 0<len(v)<110 for v in spec.values())
            and spec['source_ref'].count(':')==1)


def attach(engine, project, request, spec):
    if not valid_spec(spec):
        raise ValueError('服装接续需要明确的缺项、人物和较早原稿段落。')
    targets=request['payload']['gap_targets']
    if len(targets)!=1 or targets[0]['gap_id']!=spec['gap_id']:
        raise ValueError('服装接续只允许选择一个当前未解决的造型缺项。')
    target=targets[0]
    person=spec['person_ref'];source_ref=spec['source_ref']
    if target['kind']!='MISSING_LOOK' or person not in target['visible_without_look']:
        raise ValueError('本场没有该人物待绑定的出镜造型。')
    source_ep,pid=source_ref.split(':',1)
    st=project.get('planning_staging') or {}; frozen=st.get('frozen') or {}
    ordered=[e['id'] for e in project.get('episodes',[])]
    if source_ep not in ordered or target['episode_id'] not in ordered or ordered.index(source_ep)>=ordered.index(target['episode_id']):
        raise ValueError('服装接续证据必须在本场之前。')
    rows=engine.catalog_review_sources(project,[source_ep])
    if len(rows)!=1 or frozen.get('source_versions',{}).get(source_ep)!=rows[0]['locked_version']:
        raise ValueError('前文证据不属于当前已确认原稿。')
    source=rows[0]
    b=next((b for b in source['draft']['blocks'] if b['id']==pid),None)
    owner=next((a for a in frozen.get('catalog',[]) if a['asset_id']==person and a['asset_type']=='CHARACTER'),None)
    names=_person_names(owner or {})
    # A slash-separated production name can identify the character's earlier
    # narration name without merging another catalog identity.
    if owner:
        for label in (definition(owner).get('source_name'),owner.get('name')):
            if isinstance(label,str):names.update(part.strip().casefold() for part in label.split('/') if part.strip())
    if not b or b.get('kind')!='action' or not owner or not person_anchor(b,names):
        raise ValueError('前文证据须为该人物的原稿动作或服装描写。')
    ref_source={**source,'draft':{'blocks':[copy.deepcopy(b)]}}
    request['catalog_costume_continuity']={**spec,'episode_id':target['episode_id'],'scene_id':target['scene_id']}
    request['payload']['approved_costume_reference']={**spec,'source':ref_source,'target_scene_id':target['scene_id']}
    # Re-evaluate the permitted appearance against the one explicitly
    # approved earlier paragraph. Never relax this scene's identity or quota.
    from .missing_look import _source_blocks,look_options
    from .outfit_policy import special,inventory
    from .scene_resolution import event_index,look_rule
    assets={a['asset_id']:a for a in frozen['catalog']}
    people=[a for a in assets.values() if a['asset_type']=='CHARACTER']
    blocks=_source_blocks([ref_source])
    catalog=frozen['catalog']
    owned=look_options(catalog).get(person,[])
    rule=look_rule(assets,person,[source_ref],blocks,(),owned,event_index([ref_source],blocks,people),
                   inventory(catalog,{person})[person]['remaining']!=0)
    rule['create_refs'].pop('LOOK_A',None)
    rule['reuse_ids']=[aid for aid in owned if assets[aid].get('parent_asset_id')==person
                         and special(assets[aid]) and source_ref in _evidence(assets[aid],blocks)]
    target['look_rule']=rule
    target['optional_refs']=[]
    schema=request['response_format']['json_schema']['schema']['properties']
    schema['new_assets']['maxItems']=int(bool(rule['create_refs']))
    schema['existing_updates']['maxItems']=min(schema['existing_updates'].get('maxItems',1),1)
    result=schema['gap_results']['properties'][spec['gap_id']]
    branches=[]
    for variant in result.get('anyOf',[result]):
        fields=variant['properties']
        modes=fields['outcome']['enum']
        if 'unresolved' in modes:
            fields['outcome']['enum']=['unresolved']
        elif 'added' in modes or 'reuse' in modes:
            allowed=[]
            if rule['create_refs']:allowed.append('added')
            if rule['reuse_ids']:allowed.append('reuse')
            if not allowed:continue
            fields['outcome']['enum']=allowed
            fields['asset_ids']['items']={'type':'string'}
            if allowed==['reuse']:fields['asset_ids']['items']['enum']=rule['reuse_ids']
            fields['evidence']['minItems']=2
            field=fields['evidence']['items']['properties']['source_ref']
            field['enum']=list(dict.fromkeys([*field['enum'],source_ref]))
        else:continue
        branches.append(variant)
    schema['gap_results']['properties'][spec['gap_id']]={'anyOf':branches}
    from .catalog_task_contract import LOOK_EVIDENCE_RULE
    from .catalog_task_contract import _asset_variant
    for variant in schema['new_assets']['items']['anyOf']:
        if _asset_variant(variant,'LOOK'):
            evidence=variant['properties']['evidence']
            if evidence.get('description')==LOOK_EVIDENCE_RULE:
                evidence['description']='新增LOOK必须引用approved_costume_reference.source_ref。'
    from .catalog_gap_closure import GAP_EVIDENCE_FORMAT
    request['system']=request['system'].replace(GAP_EVIDENCE_FORMAT,
        '每个gap_results值给出outcome、asset_ids、reason和evidence。每条evidence只给source_ref，选用允许的准确集号:段号。')
    request['system']+=(
        '\n用户已确认本场沿用approved_costume_reference里该人物在较早原稿中的明确特殊造型。只处理这个gap_id。'
        '该人物本场未换装，不使用已有不相符的日常装、其他战甲或一般仪服。先检查是否有引用同一原文且完全一致的锁定造型，只有这样的编号可复用。'
        '无匹配编号且create_refs允许新增时，在new_assets交付且只交付一套归属此人的特殊LOOK（原稿特定造型用SOURCE_SCENE，符合指定类别时用对应SPECIAL编号），只表现较早原文明示的颜色、衣装和标记。'
        'new_assets自身的evidence须含approved_costume_reference.source_ref，usage_rules.episode_ids只登记目标集；不要更新前文集数、场次或原稿。'
        '若无匹配且不可新增，标unresolved并说明障碍。added或reuse的gap_results的evidence必须含较早造型锚点以及目标场本人的出镜段落编号；较早锚点不能代替本场证据，也不属于本次需要重新规划的集。'
        '只有这个明确批准的原文编号允许作为本场跨集服装依据。其他原文、人物和资产不要增补。')
    request['catalog_business_system']=request['system']
    return request


def evidence_sources(request):
    payload=request['payload']; sources=list(payload.get('confirmed_sources') or ())
    if request.get('catalog_costume_continuity'):
        sources.append(payload['approved_costume_reference']['source'])
    return sources


def verify_choice(request, target, state, ids, proof, assets, blocks):
    contract=request.get('catalog_costume_continuity')
    if not contract or target['gap_id']!=contract['gap_id']:
        return None
    anchor=contract['source_ref']
    proof_refs={p['source_ref'] for p in proof}
    if state=='unresolved':return None
    if (state not in ('added','reuse') or len(ids)!=1 or anchor not in proof_refs
            or not proof_refs.intersection(target['allowed_evidence_ids'])):
        raise ValueError('接续必须同时证明本场出镜和已批准的前文造型。')
    from .catalog_wardrobe import special
    a=assets[ids[0]];people=contract['person_ref']
    if a.get('parent_asset_id')!=people or a['asset_type']!='LOOK' or not special(a):
        raise ValueError('接续须引用归属该人物的特殊造型。')
    if anchor not in _evidence(a,blocks):
        raise ValueError('造型资产未引用已批准的前文证据。')
    return people


def verify_rebound(request,result):
    if not request.get('relationship_scene_patch'):return
    entries=result['relationships']['episodes']
    context=(request['payload'].get('catalog_reconciliation_context') or {}).get('episodes',[])
    for row in context:
        current=entries.get(row['episode_id'])
        if not current:continue
        for decision in row.get('verified_gap_results',[]):
            who=decision.get('continuity_person_ref')
            if not who:continue
            scene=next((s for s in current['scenes'] if s['scene_id']==decision['scene_id']),None)
            actor=next((p for p in (scene or {}).get('people',[]) if p.get('person_ref')==who),None)
            if not actor or actor.get('presence_type')!='visible' or actor.get('look_refs')!=decision['asset_ids']:
                raise ValueError(f"{row['episode_id']} {decision['scene_id']} 未沿用已核验的角色特殊造型，不保存错误绑定。")
