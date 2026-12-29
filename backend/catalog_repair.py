"""Repair completed catalog receipts by stable asset ID; replay older indexed edits."""
import json
import re

from .response_json import decode_response
from .snapshot_copy import copy_data

CONTRACT='R52_CATALOG_PATCH_REPAIR_V1'
LEGACY_ID_PROTOCOL='R52_CATALOG_ASSET_ID_PATCH_V1'
ID_PROTOCOL='R52_CATALOG_ASSET_ID_PATCH_V2'
LOOK_SCOPE_FIELDS={'evidence','episode_ids','evidence_paragraph_ids'}


def reconciliation_scope(job, load_ancestor):
    """Recover persisted catalog reconciliation mode from an earlier repair task."""
    if job.get('kind')!='plan_catalog':
        return {}
    batch=job.get('batch_episode_ids') or ()
    project=job.get('project_id')
    snapshot=job.get('input_snapshot') or {}
    seen={job.get('id')}
    while not job.get('catalog_reconcile'):
        parent_id=job.get('auto_repair_of_job_id')
        if not isinstance(parent_id,str) or parent_id in seen or not batch or not snapshot:
            return {}
        seen.add(parent_id)
        parent=load_ancestor(parent_id)
        if not parent or parent.get('kind')!='plan_catalog' or parent.get('project_id')!=project:
            return {}
        if set(parent.get('batch_episode_ids') or ())!=set(batch):
            return {}
        parent_snapshot=parent.get('input_snapshot') or {}
        fields=('source','draft','assets','relationships','visual_style','visual_style_revision','planning_staging')
        if any(parent_snapshot.get(key)!=snapshot.get(key) for key in fields):
            return {}
        job=parent
    result={'catalog_reconcile':True}
    if job.get('catalog_review_only') or (job.get('request') or {}).get('catalog_review_only'):
        result['catalog_review_only']=True
    return result


def _look_scope_schema(*, strict=False):
    from .catalog_contract import UPDATES, scope_schema
    if strict:
        return scope_schema('evidence','episode_ids','evidence_paragraph_ids')
    schema=copy_data(UPDATES)
    schema['properties'].pop('phases')
    schema['required'].remove('phases')
    return schema


def _scope_delta(old, new):
    """Read only explicitly declared episode/paragraph scope."""
    from .missing_look import definition
    def fields(asset):
        usage=definition(asset).get('usage_rules') or {}
        return {key:set(value or []) for key,value in {
            'evidence':asset.get('evidence'),
            'episode_ids':usage.get('episode_ids'),
            'evidence_paragraph_ids':usage.get('evidence_paragraph_ids'),
        }.items()}
    a,b=fields(old),fields(new)
    return {key:b[key]-a[key] for key in a},all(a[key]<=b[key] for key in a)


def _candidate_catalog(existing_catalog, candidate):
    """Project additive scope before looking for gaps, without accepting it."""
    locked=copy_data(list(existing_catalog))
    by_id={asset['asset_id']:asset for asset in locked}
    for update in candidate['existing_updates']:
        if not isinstance(update,dict):continue
        parent=by_id.get(update.get('asset_id'))
        if parent is None:continue
        from .missing_look import definition
        design=copy_data(definition(parent))
        usage=design.get('usage_rules') or {}
        for key in ('evidence','episode_ids','evidence_paragraph_ids','phases'):
            delta=update.get(key)
            if isinstance(delta,list) and delta and all(isinstance(value,str) for value in delta):
                target=parent if key=='evidence' else usage
                target[key]=list(dict.fromkeys((target.get(key) or [])+delta))
        if usage:design['usage_rules']=usage
        parent['definition']=design
    return locked+candidate['new_assets']


def _affected_sources(sources, issues):
    """Project only frozen source spans containing the reported evidence."""
    from .missing_look import _source_blocks
    from .source_scene_metadata import SCENE_NUMBER
    from .native import scene_header_hints

    whole_episodes=set()
    evidence={}
    for issue in issues:
        refs={}
        for ref in issue.get('source_evidence_ids',[]):
            if isinstance(ref,str) and ':' in ref:
                episode_id,paragraph_id=ref.split(':',1)
                refs.setdefault(episode_id,set()).add(paragraph_id)
        for eid,ids in refs.items():
            evidence.setdefault(eid,set()).update(ids)
        whole_episodes.update(set(issue.get('episode_ids') or [])-refs.keys())
    result=[]
    allowed={}
    by_episode=_source_blocks(sources)
    for source in sources:
        eid=source['episode_id']
        if eid not in evidence and eid not in whole_episodes:continue
        blocks=list(by_episode.get(eid,{}).values())
        ids=[row['id'] for row in blocks]
        selected=set(evidence.get(eid,()))&set(ids)
        if eid in whole_episodes or not selected:
            scoped=blocks
        else:
            hints={row['paragraph_id'] for row in scene_header_hints(blocks)}
            starts=[0]+[index for index,block in enumerate(blocks) if index and
                (block.get('kind')=='scene' or block['id'] in hints or SCENE_NUMBER.match(block['text']))]
            scoped=[]
            for start,end in zip(starts,starts[1:]+[len(blocks)]):
                if selected.intersection(ids[start:end]):
                    scoped.extend(blocks[start:end])
        if scoped:
            result.append({'episode_id':eid,'locked_version':source.get('locked_version'),
                           'draft':{'blocks':copy_data(scoped)}})
            allowed[eid]=[row['id'] for row in scoped]
    return result,allowed


def _asset_index(asset, *, locked):
    from .missing_look import definition
    d=definition(asset)
    return {key:value for key,value in {
        'asset_id':asset['asset_id'],'name':asset.get('name'),'locked':locked,
        'source_name':d.get('source_name'),'aliases':d.get('aliases'),
        'evidence':asset.get('evidence'),'parent_asset_id':asset.get('parent_asset_id'),
    }.items() if value is not None}


def _speaker_candidate_context(candidates, sources, load_sources):
    from .missing_look import _evidence, _source_blocks, definition
    from .catalog_scope_evidence import source_scene_index

    candidate_episodes={ref.split(':',1)[0] for asset in candidates for ref in asset.get('evidence') or []
                        if isinstance(ref,str) and re.fullmatch(r'EP\d+:P\d+',ref)}
    missing=candidate_episodes-{source['episode_id'] for source in sources}
    historical=load_sources(missing) if missing and load_sources else []
    blocks=_source_blocks([*sources,*historical])
    scenes=source_scene_index(blocks)
    result={}
    for asset in candidates:
        excerpts=[]
        refs=_evidence(asset,blocks)
        selected={}
        for ref in refs:
            eid,pid=ref.split(':',1)
            row=blocks[eid][pid]
            scene=scenes[ref]
            if scene not in selected or row.get('kind')=='dialogue':
                selected[scene]=ref
        for ref in list(selected.values())[:3]:
            eid,pid=ref.split(':',1)
            rows=list(blocks[eid].values())
            index=next(i for i,row in enumerate(rows) if row['id']==pid)
            scene_id=scenes[ref][1]
            nearby=rows[max(0,index-1):index+2]
            if scene_id and scene_id not in {row['id'] for row in nearby}:
                nearby=[blocks[eid][scene_id],*nearby]
            excerpts.extend({'source_evidence_id':eid+':'+row['id'],'text':row['text'][:320]} for row in nearby)
        design=definition(asset)
        result[asset['asset_id']]={
            'description':str(design.get('description') or '')[:320],
            'representation':str(design.get('representation') or '')[:120],
            'reference_only_excerpts':excerpts,
        }
    return result


def _coverage_request(candidate, existing_catalog, sources, coverage, hints, *, declared_looks_only=False,
                      load_sources=None):
    """Keep full validated inputs in the local job; dispatch a sparse repair."""
    catalog=_candidate_catalog(existing_catalog,candidate)
    by_id={asset['asset_id']:asset for asset in catalog}
    candidate_ids={row['asset_id'] for row in candidate['new_assets']}
    # Coverage repairs must never mask an existing conflicting duplicate.
    if len(by_id)!=len(catalog):return None
    character_targets={issue.get('asset_id') for issue in coverage+hints
                       if issue.get('code') in ('MISSING_LOOK','ROLE_IDENTITY_NEEDS_EVIDENCE','NON_OWNER_SPEECH_EVIDENCE')
                       and issue.get('asset_id') in candidate_ids
                       and by_id[issue['asset_id']].get('asset_type')=='CHARACTER'}
    if declared_looks_only:character_targets=set()
    missing_ids={issue['asset_id'] for issue in coverage if issue.get('code')=='MISSING_LOOK' and issue.get('asset_id') in by_id}
    character_evidence={ref for issue in coverage+hints if issue.get('code')!='MISSING_LOCATION_SCOPE'
                        for ref in (issue.get('source_evidence_ids') or [])}
    location_episodes={eid for issue in coverage if issue.get('code')=='MISSING_LOCATION_SCOPE'
                       for eid in (issue.get('episode_ids') or [])}
    location_evidence={ref for issue in coverage if issue.get('code')=='MISSING_LOCATION_SCOPE'
                       for ref in (issue.get('source_evidence_ids') or [])}
    # Every obligation must have evidence before projecting a paid repair. Do
    # not let unrelated hints conceal a target whose original references vanished.
    from .missing_look import _source_blocks
    blocks=_source_blocks(sources)
    for issue in coverage+hints:
        refs=issue.get('source_evidence_ids') or []
        if issue.get('unresolved_source_evidence') or (not refs and not (declared_looks_only and issue.get('episode_ids'))) or any(
                not isinstance(ref,str) or ':' not in ref or
                ref.split(':',1)[1] not in blocks.get(ref.split(':',1)[0],{}) for ref in refs):
            raise ValueError('目录补缺证据无法定位：'+str(issue.get('asset_id') or issue.get('source_name') or issue.get('code'))+'；原证据已保留，未发送补缺请求。')
    scoped,allowed=_affected_sources(sources,coverage+hints)
    if not scoped:
        raise ValueError('目录补缺没有可定位的冻结原文证据，已保留旧回执。')
    allowed_refs={eid+':'+pid for eid,ids in allowed.items() for pid in ids}
    for issue in coverage+hints:
        if set(issue.get('source_evidence_ids') or [])-allowed_refs or set(issue.get('episode_ids') or [])-set(allowed):
            raise ValueError('目录补缺目标与提供的原文范围不一致，未发送请求。')
    from .source_content import _speaker_catalog_index, _scoped_speaker_options
    from .missing_look import _name_key
    from source_voice_syntax_v4 import block_voice_source, OFF_CAMERA_PERSON
    speaker_index=_speaker_catalog_index(existing_catalog,blocks)
    existing_speakers={}
    speaker_targets={}
    for issue in coverage:
        if issue.get('code')!='UNLINKED_SOURCE_SPEAKER':
            continue
        label=_name_key(issue.get('source_name'))
        for ref in issue['source_evidence_ids']:
            eid,pid=ref.split(':',1)
            turn=blocks[eid][pid]
            # Retain unresolved individual candidates for model review, but
            # never turn a visual crowd into a solo speaker.
            visible=block_voice_source(turn)!=OFF_CAMERA_PERSON
            candidates=_scoped_speaker_options(speaker_index,turn.get('speaker') or issue['source_name'],
                                                eid,pid,on_camera=visible)
            eligible=candidates or [aid for aid in speaker_index.names.get(label,())
                                    if not visible or aid not in speaker_index.voice_only]
            if eligible:
                speaker_targets[ref]={'source_name':issue['source_name'],'eligible_existing_ids':sorted(eligible)}
                for aid in eligible:
                    existing_speakers.setdefault(aid,set()).add(ref)
    from .catalog_scope_evidence import prepare_scope_evidence, location_write_evidence
    evidence_policy={} if declared_looks_only else prepare_scope_evidence(sources,coverage,hints,catalog,room_review=True)
    location_authority=location_write_evidence(evidence_policy.get('model_facts',{}).get('location_scope_targets',()))
    location_ids=set(location_authority)
    asset_indices=[{key:value for key,value in _asset_index(asset,locked=asset['asset_id'] not in candidate_ids).items()
                    if key!='evidence'} for asset in catalog if asset['asset_id'] in location_ids]
    location_updates=[copy_data(row) for row in candidate['existing_updates']
                    if isinstance(row,dict) and row.get('asset_id') in location_ids]
    targets=character_targets|missing_ids
    detailed=[copy_data(by_id[aid]) for aid in sorted(targets)]
    look_rows=[copy_data(row) for row in candidate['new_assets']
               if row.get('asset_type')=='LOOK' and row.get('parent_asset_id') in character_targets]
    payload={
        'task':'plan_catalog_patch_repair','confirmed_sources':scoped,
        'technical_issues':coverage,'identity_review_hints':hints,
        'candidate':{'new_assets':detailed+look_rows,'existing_updates':location_updates},
        'catalog_index':{'people':[_asset_index(asset,locked=asset['asset_id'] not in candidate_ids) for asset in catalog
                                   if asset.get('asset_type')=='CHARACTER'],'locations':asset_indices},
        'scope_evidence':evidence_policy.get('model_facts',{}),
        'location_write_evidence':location_authority,
        'reserved_asset_ids':sorted(aid for aid,asset in by_id.items()
                                    if asset.get('asset_type') != 'CHARACTER' and aid not in location_ids),
    }
    scope={
        'source_ids':allowed,'character_target_ids':sorted(character_targets),
        'locked_look_ids':sorted(asset['asset_id'] for asset in existing_catalog if asset.get('asset_type')=='LOOK'),
        'look_target_ids':sorted(row['asset_id'] for row in look_rows),
        'missing_look_ids':sorted(missing_ids),'character_evidence':sorted(character_evidence),
        'location_episodes':sorted(location_episodes),'location_evidence':sorted(location_evidence),
        'location_ids':sorted(location_ids),'locked_asset_ids':sorted(asset['asset_id'] for asset in existing_catalog),
        'evidence_policy':evidence_policy,'location_policy_version':3,
        'location_write_evidence':location_authority,'declared_looks_only':declared_looks_only,
    }
    if speaker_targets:
        scope['speaker_scope_ids']={aid:sorted(refs) for aid,refs in existing_speakers.items()}
        scope['speaker_binding_targets']=speaker_targets
        payload['speaker_binding_targets']=speaker_targets
        payload['speaker_candidate_context']=_speaker_candidate_context(
            [by_id[aid] for aid in sorted(existing_speakers)],sources,load_sources)
    if declared_looks_only:
        scope['look_evidence_by_person']={issue['asset_id']:issue['episode_ids'] for issue in coverage}
        occupied=set(by_id)
        reserved={}
        for aid in sorted(missing_ids):
            base='LOOK_'+aid+'_BASE'
            number=1
            ref=base
            while ref in occupied:
                number+=1
                ref=f'{base}_{number}'
            reserved[aid]=ref
            occupied.add(ref)
        scope['new_look_ids']=reserved
        payload['new_look_ids']=reserved
    return payload,scope


def _refresh_location_obligations(issues, candidate, existing_catalog, sources):
    """Remove only issued location obligations resolved by the canonical projection."""
    from .source_content import catalog_gaps
    from .catalog_scope_evidence import _heading_places, _literal_places
    from .missing_look import _source_blocks
    if not any(row.get('code') == 'MISSING_LOCATION_SCOPE' for row in issues):
        return issues
    blocks = _source_blocks(sources)
    live = catalog_gaps(_candidate_catalog(existing_catalog, candidate), sources)
    outstanding = {(item['source_name'], ref) for item in live if item['code'] == 'MISSING_LOCATION_SCOPE'
                   for ref in item['source_evidence_ids']}
    result = []
    split_missing=set()
    for issue in issues:
        refs = issue.get('source_evidence_ids') or []
        if issue.get('code') != 'MISSING_LOCATION_SCOPE' or not issue.get('source_name') or not refs:
            result.append(issue)
            continue
        remaining = []
        for ref in refs:
            eid, _, pid = ref.partition(':')
            block = blocks.get(eid, {}).get(pid, {})
            if block.get('kind') != 'scene' or block.get('uncertain') or block.get('analysis_only'):
                remaining.append(ref)
                continue
            names=_heading_places(block,blocks[eid])
            if len(names)>1 and _literal_places(block)==[issue['source_name']]:
                # A historical composite obligation maps to the live places. Do
                # not carry the obsolete label into another repair request.
                split_missing.update((name,ref) for name in names if (name,ref) in outstanding)
            elif issue['source_name'] not in names or (issue['source_name'],ref) in outstanding:
                remaining.append(ref)
        if remaining:
            result.append({**issue, 'source_evidence_ids':remaining,
                           'episode_ids':list(dict.fromkeys(ref.partition(':')[0] for ref in remaining))})
    if split_missing:
        split_missing.difference_update((issue.get('source_name'),ref) for issue in result
            if issue.get('code')=='MISSING_LOCATION_SCOPE' for ref in issue.get('source_evidence_ids') or ())
        for issue in live:
            if issue.get('code')!='MISSING_LOCATION_SCOPE':continue
            refs=[ref for ref in issue['source_evidence_ids'] if (issue['source_name'],ref) in split_missing]
            if refs:
                result.append({**issue,'source_evidence_ids':refs,
                               'episode_ids':list(dict.fromkeys(ref.partition(':')[0] for ref in refs))})
    return result


def _current_coverage_issues(issues, candidate, sources):
    """Drop stale voice obligations that a current receipt replay can already satisfy."""
    from source_voice_syntax_v4 import DEVICE_VOICE, OFF_CAMERA_PERSON, block_voice_source
    from .missing_look import _source_blocks, definition
    from .source_content import collective_speech
    blocks = _source_blocks(sources)
    collective = collective_speech([], blocks)
    assets = {item.get('asset_id'): item for item in candidate['new_assets'] if isinstance(item, dict)}
    kept = []
    for issue in issues:
        refs = issue.get('source_evidence_ids') or []
        classified = set()
        for ref in refs:
            if not isinstance(ref, str) or ':' not in ref:
                classified.add(None)
                continue
            episode, paragraph = ref.split(':', 1)
            voice = block_voice_source(blocks.get(episode, {}).get(paragraph, {}))
            classified.add('collective_voice' if ref in collective else voice)
        if (issue.get('code') == 'UNLINKED_SOURCE_SPEAKER' and classified
                and classified <= {DEVICE_VOICE, 'collective_voice'}):
            continue
        if (issue.get('code') == 'MISSING_LOOK' and classified == {OFF_CAMERA_PERSON}
                and definition(assets.get(issue.get('asset_id'), {})).get('visual_reference_required') is False):
            continue
        kept.append(issue)
    return kept


def build(original_request, raw, error, *, candidate_is_decoded=False, existing_catalog=(), validation=None,
          load_sources=None):
    obj=copy_data(raw) if isinstance(raw,dict) else decode_response(raw)[0]
    if original_request.get('catalog_review_contract') and isinstance(obj,dict):
        obj.pop('coverage_decisions',None)
    if original_request.get('catalog_wire_contract') and not candidate_is_decoded:
        from .catalog_contract import decode_catalog
        obj,_=decode_catalog(obj,original_request['catalog_wire_contract'])
    candidate={}
    for field in ('new_assets','existing_updates'):
        value=obj.get(field,[])
        if not isinstance(value,list):raise ValueError('目录数组无法复用。')
        candidate[field]=copy_data(value)
    text=str(error);match=re.search(r'造型归属人物无效：([^\s]+)\s*→\s*([^\s（]+)',text)
    duplicate=re.search(r'新增资产编号重复且内容冲突：([^\s。]+)',text)
    target_ids=set(match.groups()) if match else {duplicate.group(1)} if duplicate else set()
    if (validation or {}).get('category')=='wardrobe_quota':
        target_ids.update(row['asset_id'] for row in validation.get('issues',[])
                          if row.get('code') in ('WARDROBE_QUOTA','WARDROBE_REUSE') and row.get('asset_id'))
    sources=original_request['payload'].get('confirmed_sources') or []
    from .catalog_evidence import normalize_catalog_evidence
    from .catalog_scope_evidence import restore_grounded_character_aliases
    candidate,evidence_normalizations,unresolved=normalize_catalog_evidence(candidate,sources)
    candidate,alias_normalizations=restore_grounded_character_aliases(candidate,sources)
    evidence_normalizations.extend(alias_normalizations)
    if sources and unresolved:
        raise ValueError('目录候选含无法唯一定位的原文证据，已保留：'+
                         '、'.join(dict.fromkeys(row['original'] for row in unresolved))[:500])
    if original_request.get('catalog_location_scope_contract') and existing_catalog:
        from .catalog_scope_evidence import constrain_catalog_updates, prune_conflicting_location_updates
        candidate,location_normalizations=prune_conflicting_location_updates(candidate,existing_catalog,sources)
        evidence_normalizations.extend(location_normalizations)
        candidate,location_normalizations=constrain_catalog_updates(original_request,candidate,existing_catalog,sources)
        evidence_normalizations.extend(location_normalizations)
    from . import missing_look
    from .text_rules import CATALOG_DAILY_RULE
    if (validation or {}).get('category') == 'coverage_gap' and validation.get('issues'):
        issues = _current_coverage_issues(validation['issues'], candidate, sources)
        if any(row.get('code') == 'asset_usage_scope_normalized' for row in evidence_normalizations):
            issues = _refresh_location_obligations(issues, candidate, existing_catalog, sources)
        if not issues:
            raise ValueError('本批旧缺项已按冻结原稿和现有候选核清，请重新装配原回执。')
        validation = {**validation, 'issues': issues}
    scoped=None
    declared_looks_only=bool((validation or {}).get('category')=='coverage_gap'
        and (validation or {}).get('issues')
        and all(row.get('code')=='MISSING_LOOK' for row in validation['issues']))
    if declared_looks_only:
        from .planning_batches import normalize_fixed_group_owners,normalize_anonymous_crowds
        candidate,_=normalize_fixed_group_owners(existing_catalog,candidate)
        candidate,_=normalize_anonymous_crowds(existing_catalog,candidate)
        scoped=_coverage_request(candidate,existing_catalog,sources,validation['issues'],[],declared_looks_only=True)
        if not scoped:raise ValueError('无法保留并定位现有造型缺项候选。')
    if (not declared_looks_only and original_request.get('source_content_contract')
            and (validation or {}).get('category') == 'coverage_gap'):
        issues = validation['issues']
        scoped = _coverage_request(candidate, existing_catalog, sources, issues, [], load_sources=load_sources)
    if not scoped and not declared_looks_only and not target_ids and sources and all(isinstance(row,dict) and isinstance(row.get('asset_id'),str) for row in candidate['new_assets']):
        catalog=_candidate_catalog(existing_catalog,candidate)
        coverage=missing_look.catalog_coverage_issues(catalog,sources)
        hints=missing_look.catalog_identity_review_hints(catalog,sources)
        if coverage or hints:
            scoped=_coverage_request(candidate,existing_catalog,sources,coverage,hints,load_sources=load_sources)
    if scoped:
        from .catalog_scope_evidence import LOCATION_ALIAS_RULE, LOCATION_SCOPE_RULE
        payload,scope=scoped
        payload['writable_asset_ids']={'character_changes':scope['character_target_ids'],
                                       'location_scope_updates':scope['location_ids'],
                                       'look_scope_updates':scope['look_target_ids']}
        base_system=(
            '这是既有全剧候选的定向补缺，只核对本批 technical_issues 和 identity_review_hints。'
            'confirmed_sources 只包含冻结原稿涉及的场次，不是重扫全剧的请求。逐项处理全部真实缺项；identity_review_hints 要核实原文，不能把同职业、同称谓的人当成同一人，也不能凭单纯提及建人物、定出镜或加图。'
            '已确认具体出镜而无所属或明确归属的群像LOOK者，新增合法所属LOOK。只在事实冲突的未发布候选中修正CHARACTER；无合并依据的不同实际人物可以分开，保留原候选编号用于证据对应的一个人。'
            + CATALOG_DAILY_RULE +
            '按scope_evidence.location_scope_targets核对地点及证据。同一地点沿用reusable_asset_ids给出的编号，在location_scope_updates登记。'
            + LOCATION_SCOPE_RULE + LOCATION_ALIAS_RULE +
            'room_review_asset_ids只是同一建筑同类房间或墙边的候选。核对本次原稿后，确认同一空间才提交该编号及许可段落；'
            '确为不同空间才在asset_changes新增LOCATION。若location_write_evidence为空，location_scope_updates必须为空。'
            '有待处理的technical_issues不能返回全部空数组；至少交付一个有对应原文依据的新增或范围增补。'
            '既有资产保持编号和设计，非目标候选完全不改。若确有跨场误拼身份，通过look_scope_updates仅更正目标人物对应的未发布造型适用范围；按asset_id提交episode_ids、evidence或evidence_paragraph_ids的新完整列表，不改归属、服装或其他设计。未填写的范围字段原样保留。'
            '新增及增补范围只引用本次原稿真实的单个集号:段落号，不编造编号或输出段落范围。'
            '逐字复制confirmed_sources中的集号和段落编号（包含前导零）；所有technical_issues的证据均已提供，不能跳过缺项，不能仅改为不需要图片来消除已确认的出镜造型义务。'
            '只返回一个 JSON 对象，含asset_changes、location_scope_updates、look_scope_updates三个数组。asset_changes的条目是完整资产记录：已有ID仅用于允许修改的未发布人物，新ID表示增加资产。'
            '资产编号遵循writable_asset_ids。只有character_changes列出的既有CHARACTER可提交资产修改。'
            '已有地点和造型只在各自的范围数组按已列编号更新。只为相应Schema声明的对象填写扩展字段。'
            '原稿多人共同发声保留原发声与实际出镜，不能据此增加个人或固定组合。每项只出现一次，未修改不返回。')
        if declared_looks_only:
            base_system=(CATALOG_DAILY_RULE+'依据technical_issues中模型已声明的出镜人物，为每个人物补齐所属造型，按原稿完成具体设计。'
                '仅新增归属这些人物的LOOK，保留原人物、原造型和其他资产，不能靠改人物标记消除义务。'
                'new_look_ids为各目标人物预留一个未占用的LOOK编号，逐字使用。新增LOOK引用本次的精确原文段落。'
                '只返回asset_changes、location_scope_updates、look_scope_updates；后两项为空。')
        base_system+=('新增资产不得复用catalog_index或reserved_asset_ids中的编号；'
                      '新人物及其造型分别使用空闲编号，LOOK的parent_asset_id保持该人物编号。')
        if not payload['technical_issues']:
            base_system+='仅有身份提示时，逐项核对后若无需修改，可返回三个空数组确认。'
        if scope.get('speaker_binding_targets'):
            base_system+=('speaker_binding_targets按对白原文编号列出同名候选。先比对confirmed_sources与'
                         'speaker_candidate_context中的过往身份描述及原文，再为每条对白在speaker_bindings同名键下选唯一归属。'
                         '确认同一人时填kind=existing及允许的人物编号，保留锁定身份和设计。'
                         '原文支持独立身份时填kind=new及asset_changes中实际新增的人物编号。'
                         '同一个新人物的多条对白可以使用同一编号。过往摘录仅用于区分身份，不得当作本批新增证据。'
                         'speaker_bindings中的对白证据由工作台按选定归属写入；不要在asset_changes另填这些对白编号。')
        base_system+=('未列入speaker_binding_targets的说话人缺项，必须把technical_issues中对应的说话段落编号'
                      '放在该人物的evidence中。允许补充同场出镜证据；不要用别的段落替换目标编号。')
    else:
        payload=copy_data(original_request['payload'])
        base_system=''
    targets=[{'index':i,'asset_id':row.get('asset_id'),'asset_type':row.get('asset_type')}
             for i,row in enumerate(candidate['new_assets']) if isinstance(row,dict) and row.get('asset_id') in target_ids]
    if targets:
        # Limit retry input to episodes explicitly cited by affected records;
        # keep the complete original receipt locally for indexed application.
        episodes=set()
        def collect(value):
            if isinstance(value,dict):
                for v in value.values():collect(v)
            elif isinstance(value,list):
                for v in value:collect(v)
            elif isinstance(value,str):
                m=re.match(r'^(EP\d+)(?::|$)',value)
                if m:episodes.add(m.group(1))
        for target in targets:collect(candidate['new_assets'][target['index']])
        sources=payload.get('confirmed_sources')
        if isinstance(sources,list) and episodes:
            selected=[s for s in sources if isinstance(s,dict) and s.get('episode_id') in episodes]
            if selected:payload['confirmed_sources']=selected
        payload['technical_targets']=targets
    if not scoped:payload['candidate']=candidate
    payload.update(task='plan_catalog_patch_repair',technical_error=str(error))
    system=base_system if scoped else (base_system+'\n原批次结果存在技术错误。结合确认稿、已有目录和候选结果，'
        '只给出缺失或有误条目的数组修改，不重写有效资产，不改变已锁定设计。索引从0开始，'
        '每项操作包含start_index、delete_count、replacement数组；可用空删除数插入缺项，'
        '不要新增无剧情依据的资产。只返回JSON：'
        '{"new_asset_operations":[],"existing_update_operations":[]}。')
    if targets:
        system+='technical_targets中的index是完整candidate.new_assets的零基索引。只修改这些编号对应的条目，不删除或替换其他资产，保留全部已有资产编号及成员身份；不得删除无关人物、造型或地点。'
    if (validation or {}).get('category')=='wardrobe_quota':
        system+=CATALOG_DAILY_RULE+('只删除点名的重复、超额或无据的未发布造型。重复款沿用本人的原编号，保留已有造型和其他资产。若目标是该人物当前唯一的造型候选，'
                              '可以在该编号内改为符合本阶段的本人基础日常装。已锁定的目录条目只增补本批范围及原文证据。')
    from .catalog_contract import (
        COMPACT_ASSETS_WITH_MARKERS, COMPACT_INSTRUCTIONS, SCOPE_FIELDS,
        _marker_free_schema, compact_schema, authorized_location_update_schema, scope_schema,
    )
    def operation(item):
        props={'start_index':{'type':'integer'},'delete_count':{'type':'integer'},'replacement':{'type':'array','items':item}}
        return {'type':'object','properties':props,'required':list(props),'additionalProperties':False}
    if scoped:
        option_types=('LOOK',) if declared_looks_only else ('CHARACTER','LOOK','LOCATION')
        options=[copy_data(COMPACT_ASSETS_WITH_MARKERS[kind]) for kind in option_types]
        if declared_looks_only and scope['new_look_ids']:
            options[0]['properties']['asset_id']={'type':'string','enum':list(scope['new_look_ids'].values())}
        def scoped_updates(ids, item):
            if ids:item['properties']['asset_id']={'type':'string','enum':ids}
            return {'type':'array','items':item,**({} if ids else {'maxItems':0})}
        props={'asset_changes':{'type':'array','items':{'anyOf':options}},
               'location_scope_updates':authorized_location_update_schema(scope['location_write_evidence']),
               'look_scope_updates':scoped_updates(scope['look_target_ids'],_look_scope_schema(strict=True))}
        if (payload['technical_issues'] and all(x.get('code')=='MISSING_LOCATION_SCOPE'
                for x in payload['technical_issues']) and not scope['location_write_evidence']):
            props['asset_changes']['minItems']=1
        if scope.get('speaker_binding_targets'):
            def binding_choice(kind, asset_id):
                fields={'kind':{'type':'string','enum':[kind]},'asset_id':asset_id}
                return {'type':'object','properties':fields,'required':list(fields),'additionalProperties':False}

            bindings={ref:{'anyOf':[
                binding_choice('existing',{'type':'string','enum':target['eligible_existing_ids']}),
                binding_choice('new',{'type':'string'}),
            ]} for ref,target in scope['speaker_binding_targets'].items()}
            props['speaker_bindings']={'type':'object','properties':bindings,
                                       'required':list(bindings),'additionalProperties':False}
        schema_name='r52_catalog_speaker_binding_patch_v1' if scope.get('speaker_binding_targets') else 'r52_catalog_asset_id_patch_v2'
    else:
        props={'new_asset_operations':{'type':'array','items':operation({'anyOf':list(COMPACT_ASSETS_WITH_MARKERS.values())})},
               'existing_update_operations':{'type':'array','items':operation(scope_schema(*SCOPE_FIELDS))}}
        schema_name='r52_catalog_patch_v1'
    from .uniform_visual_rules import SETTING_ZH
    if SETTING_ZH not in system:
        system+=SETTING_ZH
    system+=COMPACT_INSTRUCTIONS.replace('根对象只含new_assets和existing_updates。','')
    schema=compact_schema({'type':'object','properties':props,'required':list(props),'additionalProperties':False},
                          restrict_presence=True)
    schema=_marker_free_schema(schema)
    replay_original=copy_data(original_request)
    original_ids={a['asset_id'] for a in (existing_catalog or [])}
    if scoped and scope['location_write_evidence'] and (not replay_original.get('catalog_room_review_contract')
            or any(set(refs)-set((replay_original['payload'].get('location_write_evidence') or {}).get(aid,()))
                   for aid,refs in scope['location_write_evidence'].items() if aid in original_ids)):
        from .catalog_scope_evidence import LOCATION_AUTHORITY_ADDITIVE,initial_location_authority,location_scope_targets
        prior_targets=location_scope_targets(existing_catalog,sources)
        permissions=initial_location_authority(existing_catalog,sources,prior_targets,
            new_associations_only=replay_original.get('catalog_location_authority_contract')==LOCATION_AUTHORITY_ADDITIVE)
        replay_original['catalog_room_review_contract']=1
        if replay_original.get('catalog_location_authority_contract'):
            old_payload=replay_original['payload']
            old_payload['location_scope_targets']=prior_targets
            old_payload['location_write_evidence']=permissions
            old_payload['writable_existing_asset_ids']=sorted(set(old_payload.get('writable_existing_asset_ids') or ())|permissions.keys())
    request={'system':system,'payload':payload,'response_format':{'type':'json_schema','json_schema':{'name':schema_name,'strict':True,'schema':schema}},
        'catalog_patch_contract':CONTRACT,'catalog_compact_patch':True,'catalog_location_scope_contract':1,
        **({'catalog_batch_policy':original_request['catalog_batch_policy']}
           if original_request.get('catalog_batch_policy') else {}),
        'candidate_before_patch':candidate,'original_request':replay_original,
        'catalog_evidence_normalizations':evidence_normalizations,
        **({'catalog_coverage_repair':scope,'catalog_patch_protocol':ID_PROTOCOL} if scoped else {}),
        **({'catalog_target_ids':sorted(target_ids)} if targets else {})}
    if (validation or {}).get('category')=='wardrobe_quota':
        request['catalog_remove_wrong_look_ids']=sorted(
            row['asset_id'] for row in targets if row.get('asset_type')=='LOOK')
    if sources and not declared_looks_only:
        from .catalog_review import attach_review
        attach_review(request,_candidate_catalog(existing_catalog,candidate),payload['confirmed_sources'],
                      original_request.get('catalog_review_previous',[]))
    from .catalog_task_contract import attach
    attach(request)
    return request


def _without_evidence_scope(asset):
    from .missing_look import definition
    result=copy_data(asset)
    result.pop('evidence',None)
    design=copy_data(definition(result))
    usage=design.pop('usage_rules',{}) or {}
    retained={k:v for k,v in usage.items() if k not in ('episode_ids','evidence_paragraph_ids')}
    if retained:design['usage_rules']=retained
    result['definition']=design
    return result


def _asset_rows(rows):
    indexed={}
    for row in rows:
        aid=row.get('asset_id')
        if not isinstance(aid,str) or not aid or aid in indexed:
            raise ValueError('目录返修产生空白或重复资产编号。')
        indexed[aid]=row
    return indexed


def _location_updates(rows):
    result={}
    for row in rows:
        aid=row.get('asset_id')
        if not isinstance(aid,str) or not aid or set(row)-{'asset_id','episode_ids','evidence','evidence_paragraph_ids','phases'}:
            raise ValueError('地点范围补缺仅可新增原文证据和适用集数。')
        fields=result.setdefault(aid,{})
        for key,values in row.items():
            if key=='asset_id':continue
            if not isinstance(values,list) or any(not isinstance(value,str) for value in values):
                raise ValueError('地点范围补缺必须使用有效证据数组。')
            fields.setdefault(key,set()).update(values)
    return result


def _validate_coverage_patch(before, after, scope):
    """Allow only sparse edits proven to be inside the dispatched repair."""
    allowed_episodes=set(scope['source_ids'])
    allowed_evidence={eid+':'+ref for eid,ids in scope['source_ids'].items() for ref in ids}
    location_episodes=set(scope['location_episodes'])
    location_evidence=set(scope['location_evidence'])
    character_targets=set(scope['character_target_ids'])
    look_targets=set(scope.get('look_target_ids') or [])
    character_evidence=set(scope['character_evidence'])
    location_ids=set(scope['location_ids'])
    old,new=_asset_rows(before['new_assets']),_asset_rows(after['new_assets'])
    if list(old)!=[aid for aid in new if aid in old]:
        raise ValueError('目录补缺不得删除或移动候选资产编号。')

    def validate_scope(delta, episodes, required_evidence=None):
        evidence=delta.get('evidence',set())|delta.get('evidence_paragraph_ids',set())
        if delta.get('episode_ids',set())-episodes or evidence-allowed_evidence:
            raise ValueError('目录返修的集数或段落超出本次补缺证据范围。')
        if any(ref.split(':',1)[0] not in episodes for ref in evidence):
            raise ValueError('目录返修的证据与待补集数不一致。')
        if required_evidence is not None and not evidence.intersection(required_evidence):
            raise ValueError('目录返修的新增资产需要引用对应缺项的冻结原文证据。')

    def validate_location_scope(delta, evidence):
        validate_scope(delta,location_episodes)
        evidence_episodes={ref.split(':',1)[0] for ref in set(evidence)&allowed_evidence}
        if delta.get('episode_ids',set())-evidence_episodes:
            raise ValueError('新增地点适用集数需要同集冻结原文证据。')

    for aid,row in old.items():
        item=new[aid]
        if row==item:continue
        if row.get('asset_type')=='CHARACTER' and item.get('asset_type')=='CHARACTER' and aid in character_targets:
            delta,_=_scope_delta(row,item)
            validate_scope(delta,allowed_episodes)
        elif aid in location_ids and row.get('asset_type')=='LOCATION' and _without_evidence_scope(row)==_without_evidence_scope(item):
            delta,additive=_scope_delta(row,item)
            if not additive:raise ValueError('地点补缺不能删除已保留的适用范围和证据。')
            full,_=_scope_delta({},item)
            validate_location_scope(delta,full['evidence']|full['evidence_paragraph_ids'])
        elif aid in look_targets and row.get('asset_type')=='LOOK' and _without_evidence_scope(row)==_without_evidence_scope(item):
            additions,_=_scope_delta(row,item)
            removals,_=_scope_delta(item,row)
            validate_scope(additions,allowed_episodes)
            if removals['episode_ids']-allowed_episodes or any(ref.split(':',1)[0] not in allowed_episodes
                    for ref in removals['evidence']|removals['evidence_paragraph_ids']):
                raise ValueError('造型补缺不能移除本次证据范围之外的适用集数和原文证据。')
        else:
            raise ValueError(f'目录返修不得重写非目标资产或已保留的造型、地点设计：{aid}。')

    additions={aid:row for aid,row in new.items() if aid not in old}
    new_people={aid for aid,row in additions.items() if row.get('asset_type')=='CHARACTER'}
    for aid,row in additions.items():
        if aid in scope['locked_asset_ids']:
            raise ValueError('目录返修不得复用既有资产编号。')
        delta,_=_scope_delta({},row)
        kind=row.get('asset_type')
        if scope.get('declared_looks_only') and (kind!='LOOK' or row.get('parent_asset_id') not in scope['missing_look_ids']):
            raise ValueError('冻结前补缺只允许新增已声明人物的所属造型。')
        if scope.get('new_look_ids') and aid!=scope['new_look_ids'].get(row.get('parent_asset_id')):
            raise ValueError('补新增造型必须使用该人物预留的造型编号。')
        if kind=='CHARACTER':
            validate_scope(delta,allowed_episodes,character_evidence)
        elif kind=='LOOK' and row.get('parent_asset_id') in set(scope['missing_look_ids'])|character_targets|new_people:
            from .catalog_task_contract import look_evidence
            per_person=scope.get('look_evidence_by_person',{}).get(row.get('parent_asset_id'))
            validate_scope(delta, allowed_episodes if per_person is None else set(per_person))
            if not look_evidence(row):
                raise ValueError(f'补新增造型 {aid} 需引用本次冻结原稿段落。')
        elif kind=='LOCATION' and location_episodes:
            validate_scope(delta,location_episodes,location_evidence or allowed_evidence)
            validate_location_scope(delta,delta['evidence']|delta['evidence_paragraph_ids'])
        else:
            raise ValueError('目录返修涉及与本次缺项无关的新增资产。')

    old_updates=_location_updates(before['existing_updates'])
    new_updates=_location_updates(after['existing_updates'])
    for aid in old_updates.keys()|new_updates.keys():
        previous,current=old_updates.get(aid,{}),new_updates.get(aid,{})
        if previous==current:continue
        speaker_refs=(scope.get('speaker_scope_ids') or {}).get(aid)
        if not speaker_refs and (aid not in location_ids or aid not in scope['locked_asset_ids']):
            raise ValueError('目录返修只能对已有目标地点增补适用范围。')
        if any(not values<=current.get(key,set()) for key,values in previous.items()) or current.get('phases',set())!=previous.get('phases',set()):
            raise ValueError('地点补缺不得删除原范围或改写阶段设计。')
        delta={key:values-previous.get(key,set()) for key,values in current.items()}
        if speaker_refs:
            validate_scope(delta,allowed_episodes)
            if (delta.get('evidence',set())|delta.get('evidence_paragraph_ids',set()))-set(speaker_refs):
                raise ValueError('已有说话人的范围增补超出对应的冻结对白。')
            continue
        validate_location_scope(delta,current.get('evidence',set())|current.get('evidence_paragraph_ids',set()))
    if scope.get('evidence_policy'):
        from .catalog_scope_evidence import check_scope_evidence
        check_scope_evidence(before,after,scope)


def _decode_patch_row(row, *, update=False, look_scope=False):
    from .catalog_contract import (
        ASSETS, COMPACT_CONTRACT, UPDATES, _with_presence, decode_catalog,
        repair_nonnull_presence, unpack_asset, unpack_object,
    )
    if not isinstance(row,dict):
        raise ValueError('目录返修条目必须为对象。')
    if '_extra_fields' not in row:return copy_data(row)
    if '_present_fields' not in row and not (update or look_scope):
        decoded,_=decode_catalog({'new_assets':[row],'existing_updates':[]},COMPACT_CONTRACT)
        return decoded['new_assets'][0]
    schema=_look_scope_schema() if look_scope or (update and 'phases' not in row) else UPDATES if update else ASSETS.get(row.get('asset_type'))
    if schema is None:raise ValueError('资产类型无效。')
    fixed,_=repair_nonnull_presence(_with_presence(row,[], '$'),schema)
    return unpack_object(fixed,schema) if update or look_scope else unpack_asset(fixed)


def _id_response_keys(protocol, scope=None):
    keys={'asset_changes','location_scope_updates'}
    if protocol==ID_PROTOCOL:keys.add('look_scope_updates')
    if (scope or {}).get('speaker_scope_ids'):keys.add('character_scope_updates')
    return keys


def missing_look_number_collision(job):
    """Identify a new, required LOOK that collided with a protected ID."""
    request=job.get('request') or {}
    scope=request.get('catalog_coverage_repair') or {}
    if not scope.get('declared_looks_only') or scope.get('new_look_ids') or not job.get('raw'):
        return False
    try:
        reply=decode_response(job['raw'])[0]
    except ValueError:
        return False
    if not isinstance(reply,dict) or not isinstance(reply.get('asset_changes'),list):
        return False
    occupied=set(scope['locked_asset_ids'])|{row['asset_id'] for row in request['candidate_before_patch']['new_assets']}
    return any(isinstance(row,dict) and row.get('asset_type')=='LOOK'
               and row.get('parent_asset_id') in scope['missing_look_ids']
               and row.get('asset_id') in occupied for row in reply['asset_changes'])


def _project_look_scope(original, returned):
    from .missing_look import definition
    old_usage=definition(original).get('usage_rules') or {}
    new_usage=definition(returned).get('usage_rules')
    if new_usage is not None and not isinstance(new_usage,dict):
        raise ValueError('造型范围更新必须使用结构化适用范围。')
    before={**old_usage,'evidence':original.get('evidence')}
    after={**(new_usage or {}),'evidence':returned.get('evidence')}
    return {key:after[key] for key in sorted(LOOK_SCOPE_FIELDS)
            if after.get(key) is not None and after[key]!=before.get(key)}


def _recover_new_look_numbers(request, changes, obj, audit):
    """Recover an isolated number collision without changing an identity or reference."""
    scope=request['catalog_coverage_repair']
    locked=set(scope['locked_asset_ids'])
    original=request['original_request']['payload'].get('existing_assets',[])
    frozen_looks=set(scope.get('locked_look_ids') or ())
    frozen_looks.update(row['asset_id'] for row in original if row.get('asset_type')=='LOOK')
    candidate_ids={row['asset_id'] for row in request['candidate_before_patch']['new_assets']}
    occupied=locked|candidate_ids|changes.keys()
    new_people={aid for aid,row in changes.items()
                if row.get('asset_type')=='CHARACTER' and aid not in locked and aid not in candidate_ids}
    if not new_people:
        return changes

    def mentions(value, aid):
        if isinstance(value,dict):
            return any(mentions(v,aid) for v in value.values())
        if isinstance(value,list):
            return any(mentions(v,aid) for v in value)
        return isinstance(value,str) and re.search(r'(?<![\w])'+re.escape(aid)+r'(?![\w])',value) is not None

    next_number=max((int(match[1]) for aid in occupied if (match:=re.fullmatch(r'LOOK_(\d+)',aid))),default=0)+1
    result={}
    for aid,row in changes.items():
        if (aid in frozen_looks and aid in locked and aid not in candidate_ids
                and re.fullmatch(r'LOOK_\d+',aid) and row.get('asset_type')=='LOOK'
                and row.get('parent_asset_id') in new_people
                and not mentions({key:value for key,value in row.items() if key!='asset_id'},aid)
                and not any(mentions(value,aid) for key,value in changes.items() if key!=aid)
                and not any(mentions(value,aid) for key,value in obj.items() if key!='asset_changes')):
            replacement=f'LOOK_{next_number:03d}'
            next_number+=1
            result[replacement]={**row,'asset_id':replacement}
            audit.append({'code':'new_look_id_collision','previous':aid,'asset_id':replacement,
                          'parent_asset_id':row['parent_asset_id']})
        else:
            result[aid]=row
    return result


def _repair_speaker_evidence(request, changes, audit):
    from .catalog_scope_evidence import _person_names, person_anchor, source_scene_index
    from .missing_look import _name_key, _source_blocks, definition
    blocks=_source_blocks(request['payload']['confirmed_sources'])
    scenes=source_scene_index(blocks)
    scope=request['catalog_coverage_repair']
    people={}
    for row in changes.values():
        if row.get('asset_type')=='CHARACTER' and row['asset_id'] not in scope['locked_asset_ids']:
            for label in _person_names(row):
                people.setdefault(label,[]).append(row)
    for issue in request['payload'].get('technical_issues',[]):
        if issue.get('code')!='UNLINKED_SOURCE_SPEAKER':continue
        label=_name_key(issue.get('source_name'))
        options=people.get(label,[])
        if len(options)!=1:continue
        asset=options[0]
        design=definition(asset)
        original=list(asset.get('evidence') or [])
        notes=design.get('source_notes')
        evidence=original+(notes if isinstance(notes,list) else [])
        anchors=set()
        targets=set(issue.get('source_evidence_ids') or [])-scope.get('speaker_binding_targets',{}).keys()
        for ref in evidence:
            if not isinstance(ref,str) or ref not in scenes:continue
            eid,pid=ref.split(':',1)
            if person_anchor(blocks[eid][pid],{label}):anchors.add(scenes[ref])
        fixed=[ref for ref in original if ref in scenes]
        confirmed=[ref for ref in sorted(targets) if scenes.get(ref) in anchors]
        if confirmed:
            fixed=list(dict.fromkeys([*fixed,*confirmed]))
            if fixed!=original:
                asset['evidence']=fixed
                audit.append({'code':'catalog_speaker_evidence_recovered','asset_id':asset['asset_id'],
                              'removed_refs':[ref for ref in original if ref not in fixed],
                              'added_refs':[ref for ref in fixed if ref not in original]})


def _retire_scope_only_people(assets, confirmations, request, audit):
    """Remove an unpublished scope record when the same reply confirms its locked owner."""
    from .catalog_scope_evidence import _person_names
    from .missing_look import definition

    allowed_definition={'description','description_origin','source_name','aliases','source_character_ref',
                        'source_notes','usage_rules','entity_kind','role_tier','representation'}
    known={row['asset_id']:row for row in request['payload'].get('catalog_index',{}).get('people',[])
           if row.get('locked') is True}
    retired=set()
    for aid,row in assets.items():
        fields=definition(row)
        owner=fields.get('source_character_ref')
        if row.get('asset_type')!='CHARACTER' or owner not in confirmations or owner not in known:
            continue
        issued={**known[owner],'definition':known[owner]}
        if (set(fields)-allowed_definition or not _person_names(row).intersection(_person_names(issued))
                or row.get('parent_asset_id')):
            continue
        representation=fields.get('representation')
        if representation and representation!='existing_identity_scope' and not (
                isinstance(representation,str) and '已登记人物' in representation and '范围' in representation):
            continue
        usage=fields.get('usage_rules') or {}
        if not isinstance(usage,dict) or set(usage)-{'episode_ids','evidence_paragraph_ids'}:
            continue
        refs=set(row.get('evidence') or ())|set(usage.get('evidence_paragraph_ids') or ())
        if not refs or not refs.issubset(confirmations[owner]):
            continue
        episodes={ref.split(':',1)[0] for ref in refs}
        notes=fields.get('source_notes') or []
        if set(usage.get('episode_ids') or ())-episodes or any(note not in refs for note in notes):
            continue
        marker=re.compile(r'(?<![\w])'+re.escape(aid)+r'(?![\w])')
        if any(marker.search(json.dumps(other,ensure_ascii=False)) for key,other in assets.items() if key!=aid):
            continue
        retired.add(aid)
        audit.append({'code':'catalog_existing_speaker_scope_consolidated','asset_id':aid,
                      'owner_id':owner,'source_evidence_ids':sorted(refs)})
    return retired


def _retain_speaker_card_design(request, baseline, changes, audit):
    from .catalog_scope_evidence import _person_names
    from .missing_look import _name_key, _source_blocks

    original = _asset_rows(baseline['new_assets'])
    scope = request['catalog_coverage_repair']
    sources = _source_blocks(request['payload']['confirmed_sources'])
    locked = (request['payload'].get('catalog_index') or {}).get('characters', [])
    issued = set(scope['character_evidence'])
    for issue in request['payload'].get('technical_issues', []):
        if issue.get('code') != 'UNLINKED_SOURCE_SPEAKER':
            continue
        label = _name_key(issue.get('source_name'))
        owners = [row for row in [*original.values(), *locked]
                  if row.get('asset_type', 'CHARACTER') == 'CHARACTER' and label in _person_names(row)]
        if len({row.get('asset_id') for row in owners}) != 1:
            continue
        aid = owners[0]['asset_id']
        prior, incoming = original.get(aid), changes.get(aid)
        if (not prior or not incoming or incoming.get('asset_type') != 'CHARACTER'
                or aid in scope['character_target_ids'] or label not in _person_names(incoming)
                or incoming.get('parent_asset_id') != prior.get('parent_asset_id')):
            continue
        submitted = set(incoming.get('evidence') or ())
        grounded = []
        for ref in issue.get('source_evidence_ids', []):
            if ref not in issued.intersection(submitted) or ':' not in ref:
                continue
            eid, pid = ref.split(':', 1)
            row = sources.get(eid, {}).get(pid, {})
            if (pid in scope['source_ids'].get(eid, ()) and row.get('kind') == 'dialogue'
                    and not row.get('uncertain') and not row.get('analysis_only')
                    and _name_key(row.get('speaker')) == label):
                grounded.append(ref)
        if not grounded:
            continue
        prior['evidence'] = list(dict.fromkeys([*(prior.get('evidence') or ()), *grounded]))
        changes.pop(aid)
        audit.append({'code': 'retained_speaker_card_design', 'asset_id': aid,
                      'source_evidence_ids': grounded})


def _merge_by_asset_id(request, obj, look_scope_repairs=None):
    protocol=request['catalog_patch_protocol']
    scope=request['catalog_coverage_repair']
    if not isinstance(obj,dict) or set(obj)!=_id_response_keys(protocol,scope) or any(not isinstance(rows,list) for rows in obj.values()):
        raise ValueError('目录补缺必须按合同返回编号数组，不接受数组索引。')
    from .catalog_evidence import normalize_catalog_evidence
    issued_sources=request['original_request']['payload'].get('confirmed_sources',[])
    before,baseline_audit,_=normalize_catalog_evidence(request['candidate_before_patch'],issued_sources)
    if look_scope_repairs is not None:look_scope_repairs.extend(baseline_audit)
    decoded={'new_assets':[_decode_patch_row(row) for row in obj['asset_changes']]}
    decoded,change_audit,invalid=normalize_catalog_evidence(decoded,issued_sources)
    if invalid:raise ValueError('目录返修含无法唯一定位的原文证据：'+str(invalid[0]['original']))
    if look_scope_repairs is not None:look_scope_repairs.extend(change_audit)
    changes=_asset_rows(decoded['new_assets'])
    from .catalog_scope_evidence import (LOCATION_SCOPE_REFS, location_scope_update, saved_location_scope_update,
                                        location_write_evidence, restore_grounded_location_aliases)
    updates=_asset_rows([copy_data(row) if isinstance(row,dict) and LOCATION_SCOPE_REFS in row else _decode_patch_row(row,update=True)
                         for row in obj['location_scope_updates']])
    look_targets=set(scope.get('look_target_ids') or [])
    look_updates=_asset_rows([_decode_patch_row(row,look_scope=True) for row in obj.get('look_scope_updates',[])])
    projected=[]
    fixed, aliases = restore_grounded_location_aliases({'new_assets': list(changes.values())},
                                                        request['payload'].get('confirmed_sources') or ())
    changes = _asset_rows(fixed['new_assets'])
    projected.extend(aliases)
    _repair_speaker_evidence(request,changes,projected)
    if protocol == ID_PROTOCOL and look_scope_repairs is not None:
        _retain_speaker_card_design(request, before, changes, projected)
    candidate = copy_data(before)
    assets = _asset_rows(candidate['new_assets'])
    if protocol==ID_PROTOCOL and look_scope_repairs is not None:
        changes=_recover_new_look_numbers(request,changes,obj,projected)
    location_targets=((scope.get('evidence_policy') or {}).get('model_facts') or {}).get('location_scope_targets') or []
    if protocol==ID_PROTOCOL and location_targets:
        from .missing_look import _source_blocks
        sources=_source_blocks(request['payload']['confirmed_sources'])
    for aid,row in changes.items():
        if {'start_index','delete_count','replacement'}&row.keys():
            raise ValueError('资产增补以编号为准，不接受索引操作字段。')
        if aid in assets and (assets[aid].get('asset_type')=='LOCATION' or row.get('asset_type')=='LOCATION'):
            raise ValueError('已有地点只可按编号增补范围，不能替换完整记录。')
        original=assets.get(aid)
        if protocol==ID_PROTOCOL and original and (original.get('asset_type')=='LOOK' or row.get('asset_type')=='LOOK'):
            if (look_scope_repairs is None or aid not in look_targets or aid in look_updates
                    or original.get('asset_type')!='LOOK' or row.get('asset_type')!='LOOK'
                    or not original.get('parent_asset_id') or row.get('parent_asset_id')!=original['parent_asset_id']):
                raise ValueError(f'已有LOOK只可按编号修改适用范围和证据，不能替换完整记录。资产 {aid}')
            fields=_project_look_scope(original,row)
            if fields:look_updates[aid]={'asset_id':aid,**fields}
            projected.append({'code':'existing_look_scope_projection','asset_id':aid,'scope_fields':list(fields)})
            continue
        if protocol==ID_PROTOCOL and location_targets and row.get('asset_type')=='LOCATION' and isinstance(row.get('name'),str):
            row=_verified_location_addition(row,location_targets,sources) or row
        assets[aid]=row
    known_locations=set(scope['location_ids'])
    location_policy_v3=scope.get('location_policy_version')==3
    authorization=location_write_evidence(location_targets)
    if location_policy_v3 and (authorization != scope.get('location_write_evidence')
                               or set(authorization) != known_locations):
        raise ValueError('地点许可表与本批冻结原文证据不一致。')
    locked_ids=set(scope['locked_asset_ids'])
    from .catalog_contract import normalize_scope_update
    location_index={row['asset_id']:row for row in (request['payload'].get('catalog_index') or {}).get('locations',())}
    previous_updates={row['asset_id']:row for row in candidate['existing_updates']}
    for aid,values in updates.items():
        if aid not in known_locations or aid in changes:
            raise ValueError('只可补充已登记地点的适用范围，新地点应写在资产增补内。')
        issued=location_index.get(aid) or assets.get(aid)
        if LOCATION_SCOPE_REFS in values or location_policy_v3:
            allowed=set(authorization.get(aid, ()))
            if not location_targets and not location_policy_v3:
                allowed=set(scope['location_evidence'])
            values=location_scope_update(values,allowed_refs=allowed)
        else:
            values=normalize_scope_update(values,issued)
            if not values.get('phases'):
                values=saved_location_scope_update(values,location_targets,issued,projected)
        if values.get('phases'):
            raise ValueError('地点范围增补只能追加证据及适用集数。')
        additions={key:values[key] for key in ('evidence','episode_ids','evidence_paragraph_ids') if key in values}
        if any(not isinstance(rows,list) or any(not isinstance(ref,str) for ref in rows) for rows in additions.values()):
            raise ValueError('地点范围增补必须使用有效证据数组。')
        if aid in locked_ids:
            target=previous_updates.get(aid)
            if target is None:
                if any(additions.values()):
                    candidate['existing_updates'].append({'asset_id':aid,**additions})
            else:
                for key,refs in additions.items():
                    if refs:target[key]=list(dict.fromkeys((target.get(key) or [])+refs))
            continue
        asset=assets.get(aid)
        if not asset or asset.get('asset_type')!='LOCATION':
            raise ValueError('地点范围增补未关联候选地点。')
        from .missing_look import definition
        design=copy_data(definition(asset))
        usage=copy_data(design.get('usage_rules') or {})
        for key,refs in additions.items():
            target=asset if key=='evidence' else usage
            if refs:target[key]=list(dict.fromkeys((target.get(key) or [])+refs))
        if usage:design['usage_rules']=usage
        asset['definition']=design
    claims={}
    for aid,row in _asset_rows(obj.get('character_scope_updates',[])).items():
        allowed=(scope.get('speaker_scope_ids') or {}).get(aid,())
        refs=row.get('source_evidence_ids')
        if set(row)!={'asset_id','source_evidence_ids'} or not isinstance(refs,list) or not refs or any(
                not isinstance(ref,str) or ref not in allowed for ref in refs):
            raise ValueError('人物范围更新必须对应合法的本批对白证据。')
        for ref in dict.fromkeys(refs):
            claims.setdefault(ref,[]).append(aid)
    confirmed_speakers={}
    for ref,owners in claims.items():
        if len(owners)>1:
            projected.append({'code':'catalog_speaker_binding_conflict','source_evidence_id':ref,'asset_ids':sorted(owners)})
            continue
        confirmed_speakers.setdefault(owners[0],[]).append(ref)
    for aid,refs in confirmed_speakers.items():
        target=previous_updates.get(aid)
        if target is None:
            target={'asset_id':aid}
            candidate['existing_updates'].append(target)
        target['evidence']=list(dict.fromkeys((target.get('evidence') or [])+refs))
        target['episode_ids']=list(dict.fromkeys((target.get('episode_ids') or [])+[ref.split(':',1)[0] for ref in refs]))
    projected_ids={item['asset_id'] for item in projected if item['code']=='existing_look_scope_projection'}
    for aid,values in look_updates.items():
        values=normalize_scope_update(values,assets.get(aid),LOOK_SCOPE_FIELDS)
        if aid not in look_targets or (aid in changes and aid not in projected_ids) or assets.get(aid,{}).get('asset_type')!='LOOK':
            raise ValueError('造型范围更新只能修改本次授权的未发布LOOK。')
        if set(values)-LOOK_SCOPE_FIELDS-{'asset_id'} or not LOOK_SCOPE_FIELDS.intersection(values):
            raise ValueError('造型范围更新只能包含适用集数和证据。')
        from .missing_look import definition
        asset=assets[aid]
        design=copy_data(definition(asset))
        usage=copy_data(design.get('usage_rules') or {})
        for key in LOOK_SCOPE_FIELDS.intersection(values):
            refs=values[key]
            if not isinstance(refs,list) or any(not isinstance(ref,str) for ref in refs):
                raise ValueError('造型范围更新必须使用有效证据数组。')
            target=asset if key=='evidence' else usage
            target[key]=list(dict.fromkeys(refs))
        if usage:design['usage_rules']=usage
        asset['definition']=design
    retired=_retire_scope_only_people(assets,confirmed_speakers,request,projected) if confirmed_speakers else set()
    candidate['new_assets']=[row for aid,row in assets.items() if aid not in retired]
    candidate,reference_repairs,unresolved=normalize_catalog_evidence(candidate,issued_sources)
    if unresolved:
        raise ValueError('目录返修含无法唯一定位的原文证据：'+str(unresolved[0]['original']))
    if look_scope_repairs is not None:look_scope_repairs.extend(reference_repairs)
    if candidate==before:
        has_gaps=scope['missing_look_ids'] or scope['location_episodes']
        confirms_hints=(protocol==ID_PROTOCOL and not has_gaps and
                        request['payload'].get('identity_review_hints') and not any(obj.values()))
        if not confirms_hints and not request.get('catalog_review_contract'):
            issues=request['payload'].get('technical_issues') or []
            if issues and all(row.get('code')=='MISSING_LOCATION_SCOPE' for row in issues):
                from .catalog_task_contract import CatalogValidationError
                raise CatalogValidationError('coverage_gap',issues,'targeted_repair')
            raise ValueError('目录返修没有修改。')
    baseline=before if not retired else {**before,'new_assets':[row for row in before['new_assets'] if row['asset_id'] not in retired]}
    _validate_coverage_patch(baseline,candidate,scope)
    if look_scope_repairs is not None:look_scope_repairs.extend(projected)
    return candidate


def merge(request, raw):
    return merge_result(request,decode_response(raw)[0])


def recover_prefix(request, raw):
    """Salvage closed patch rows without marking the interrupted request complete."""
    from .catalog_continuation import complete_rows
    scope=request.get('catalog_coverage_repair') or {}
    if request.get('catalog_patch_protocol')!=ID_PROTOCOL or request.get('catalog_review_contract'):
        return None
    keys=_id_response_keys(ID_PROTOCOL,scope)
    binding_mode=bool(scope.get('speaker_binding_targets'))
    if binding_mode:
        keys.remove('character_scope_updates')
    obj=complete_rows(raw,keys,object_fields=('speaker_bindings',) if binding_mode else ())
    if not obj or not any(obj.values()):
        return None
    audit=[]
    try:
        candidate=merge_result(request,obj,look_scope_repairs=audit)
    except ValueError:
        candidate=merge_independent_repairs(request,obj,audit)
    return (candidate,audit) if candidate else None


def assembled_request(request):
    """Restore the original scope and keep the current patch contract for replay."""
    original=copy_data(request['original_request'])
    original.pop('catalog_wire_contract',None)
    if request.get('catalog_task_contract'):
        original['catalog_task_contract']=copy_data(request['catalog_task_contract'])
    if request.get('catalog_coverage_repair'):
        original['catalog_source_review_policy']=True
    return original


def unchanged_location_gaps(job):
    request=job.get('request') or {}
    if not request.get('catalog_compact_patch'):
        return False
    def keys(issues):
        return {(issue.get('code'), issue.get('source_name'), tuple(sorted(issue.get('source_evidence_ids') or ())))
                for issue in issues}
    before=request['payload'].get('technical_issues') or []
    validation=job.get('catalog_validation') or {}
    after=validation.get('issues') or []
    return (validation.get('category')=='coverage_gap' and bool(before)
            and all(issue.get('code')=='MISSING_LOCATION_SCOPE' for issue in before)
            and keys(before)==keys(after))


def refresh_location_policy(request, existing_catalog):
    scope=request.get('catalog_coverage_repair') or {}
    if not scope.get('location_episodes') or scope.get('location_policy_version') in (2,3):
        return request
    from .catalog_scope_evidence import prepare_scope_evidence
    sources=request['original_request']['payload']['confirmed_sources']
    payload=request['payload']
    catalog=_candidate_catalog(existing_catalog,request['candidate_before_patch'])
    evidence=prepare_scope_evidence(sources,payload['technical_issues'],payload.get('identity_review_hints',[]),catalog)
    return {**request,'catalog_coverage_repair':{**scope,'evidence_policy':evidence,'location_policy_version':2}}


def _project_speaker_bindings(request, obj, audit, *, partial=False):
    from .catalog_scope_evidence import _person_names
    from .missing_look import _name_key

    scope=request['catalog_coverage_repair']
    targets=scope.get('speaker_binding_targets')
    if not targets:
        return obj
    keys=_id_response_keys(ID_PROTOCOL,scope)-{'character_scope_updates'}
    if (not isinstance(obj,dict) or set(obj)!=keys|{'speaker_bindings'}
            or any(not isinstance(obj[key],list) for key in keys)
            or not isinstance(obj['speaker_bindings'],dict)):
        raise ValueError('目录补缺必须返回逐条对白归属及资产数组。')

    decisions=obj['speaker_bindings']
    if not partial and decisions.keys()!=targets.keys():
        raise ValueError('逐条对白归属须完整覆盖本次指定的原文编号。')
    assets=[]
    new_people={}
    for raw in obj['asset_changes']:
        try:
            row=_decode_patch_row(raw)
        except (ValueError,KeyError,TypeError):
            if not partial:
                raise
            assets.append(raw)
            continue
        aid=row.get('asset_id')
        if row.get('asset_type')=='CHARACTER' and isinstance(aid,str):
            new_people.setdefault(aid,[]).append(row)
            # A managed paragraph gets its owner exclusively from the binding object.
            if isinstance(row.get('evidence'),list):
                row['evidence']=[ref for ref in row['evidence'] if not isinstance(ref,str) or ref not in targets]
            definition=row.get('definition')
            usage=definition.get('usage_rules') if isinstance(definition,dict) else None
            if isinstance(usage,dict) and isinstance(usage.get('evidence_paragraph_ids'),list):
                usage['evidence_paragraph_ids']=[ref for ref in usage['evidence_paragraph_ids']
                                                 if not isinstance(ref,str) or ref not in targets]
        assets.append(row)
    locked=set(scope['locked_asset_ids'])|{row['asset_id'] for row in request['candidate_before_patch']['new_assets']}
    existing={}
    for ref,target in targets.items():
        choice=decisions.get(ref)
        aid=choice.get('asset_id') if isinstance(choice,dict) else None
        if isinstance(aid,str) and set(choice)=={'kind','asset_id'}:
            if choice['kind']=='existing' and aid in target['eligible_existing_ids']:
                existing.setdefault(aid,[]).append(ref)
                continue
            owners=new_people.get(aid,[])
            if (choice['kind']=='new' and aid not in locked and len(owners)==1
                    and _name_key(target['source_name']) in _person_names(owners[0])):
                owner=owners[0]
                owner['evidence']=list(dict.fromkeys([*(owner.get('evidence') or []),ref]))
                continue
        if not partial:
            raise ValueError(f'对白归属无效：{ref} 未绑定允许的既有人物或本次新增的同名人物。')
        audit.append({'code':'catalog_speaker_binding_unresolved','source_evidence_id':ref})
    return {**{key:obj[key] for key in keys},'asset_changes':assets,
            'character_scope_updates':[{'asset_id':aid,'source_evidence_ids':refs} for aid,refs in existing.items()]}


def merge_result(request, obj, *, look_scope_repairs=None):
    """Merge a decoded reply, optionally projecting only existing LOOK scope."""
    if request.get('catalog_review_contract') and isinstance(obj,dict):
        obj=copy_data(obj);obj.pop('coverage_decisions',None)
    if request.get('catalog_patch_protocol') in (ID_PROTOCOL,LEGACY_ID_PROTOCOL):
        return _merge_by_asset_id(request,_project_speaker_bindings(request,obj,[]),look_scope_repairs)
    if request.get('catalog_patch_protocol') is not None:
        raise ValueError('未知目录返修结果协议。')
    if not isinstance(obj,dict) or set(obj)!={'new_asset_operations','existing_update_operations'}:raise ValueError('目录返修操作格式不完整。')
    for key in ('new_asset_operations','existing_update_operations'):
        if not isinstance(obj[key],list):raise ValueError('目录返修操作必须为数组。')
        for op in obj[key]:
            if not isinstance(op,dict) or not isinstance(op.get('replacement'),list): continue
            for i,row in enumerate(op['replacement']):
                op['replacement'][i]=_decode_patch_row(row,update=key=='existing_update_operations')
    if set(obj)!={'new_asset_operations','existing_update_operations'}:raise ValueError('目录返修操作格式不完整。')
    candidate=copy_data(request['candidate_before_patch']);changed=False
    targets=set(request.get('catalog_target_ids') or [])
    original_ids={x.get('asset_id') for x in candidate['new_assets'] if isinstance(x,dict) and x.get('asset_id')}
    for field,key in (('new_assets','new_asset_operations'),('existing_updates','existing_update_operations')):
        ops=obj[key];rows=candidate[field];spans=[]
        if not isinstance(ops,list):raise ValueError('目录返修操作必须为数组。')
        for op in ops:
            if not isinstance(op,dict) or set(op)!={'start_index','delete_count','replacement'}:raise ValueError('目录返修操作字段无效。')
            start=op['start_index'];count=op['delete_count'];replacement=op['replacement']
            if type(start) is not int or type(count) is not int or start<0 or count<0 or start+count>len(rows) or not isinstance(replacement,list) or any(not isinstance(x,dict) for x in replacement) or (not count and not replacement):raise ValueError('目录返修操作范围无效。')
            if targets and (field!='new_assets' or any(x.get('asset_id') not in targets for x in rows[start:start+count]+replacement)):
                raise ValueError('目录返修涉及无关资产，已拒绝应用。')
            end=start+count
            if any(start<e and s<end or start==s for s,e in spans):raise ValueError('目录返修操作重叠。')
            spans.append((start,end));changed=True
        for op in sorted(ops,key=lambda x:x['start_index'],reverse=True):
            rows[op['start_index']:op['start_index']+op['delete_count']]=copy_data(op['replacement'])
    if not changed:raise ValueError('目录返修没有修改。')
    removable=set(request.get('catalog_remove_wrong_look_ids') or ()) & targets
    if targets and not (original_ids-removable).issubset({x.get('asset_id') for x in candidate['new_assets'] if isinstance(x,dict)}):
        raise ValueError('目录返修删除了已有资产编号，已拒绝应用。')
    if request.get('catalog_coverage_repair'):
        _validate_coverage_patch(request['candidate_before_patch'],candidate,request['catalog_coverage_repair'])
    return candidate


def merge_independent_repairs(request, obj, audit):
    """Keep independently valid edits from a rejected additive patch."""
    scope=request.get('catalog_coverage_repair') or {}
    keys=_id_response_keys(ID_PROTOCOL,scope)
    if (request.get('catalog_patch_protocol')!=ID_PROTOCOL or scope.get('character_target_ids')
            or request.get('catalog_review_contract')):
        return None
    rejected=[]
    try:
        obj=_project_speaker_bindings(request,obj,rejected,partial=True)
    except ValueError:
        return None
    if not isinstance(obj,dict) or set(obj)!=keys or any(not isinstance(rows,list) for rows in obj.values()):
        return None
    changes=obj['asset_changes']
    new_people={row.get('asset_id') for row in changes if isinstance(row,dict)
                and isinstance(row.get('asset_id'),str) and row.get('asset_type')=='CHARACTER'}
    operations={}
    for field,rows in obj.items():
        for index,row in enumerate(rows):
            aid=row.get('asset_id') if isinstance(row,dict) else None
            if not isinstance(aid,str):
                aid=f'{field}[{index}]'
            parent=row.get('parent_asset_id') if isinstance(row,dict) else None
            target=parent if isinstance(parent,str) and parent in new_people else aid
            operation=operations.setdefault(target,{key:[] for key in obj})
            operation[field].append(row)
    accepted={key:[] for key in obj}
    for target,operation in operations.items():
        try:
            _merge_by_asset_id(request,operation,[])
        except (ValueError,KeyError,TypeError) as exc:
            rejected.append({'code':'catalog_patch_edit_rejected','asset_id':target,'reason':str(exc)})
        else:
            for field,rows in operation.items():accepted[field].extend(rows)
    if not rejected or not any(accepted.values()):
        return None
    merged=_merge_by_asset_id(request,accepted,audit)
    audit.extend(rejected)
    return merged


def _verified_location_addition(item, targets, sources):
    """Derive missing availability only from exact, scoped scene headings."""
    from .catalog_scope_evidence import _heading_places, _place_key
    from .missing_look import definition

    design=copy_data(definition(item))
    usage=copy_data(design.get('usage_rules') or {})
    if not isinstance(usage,dict):return None
    declared=(item.get('evidence'),usage.get('evidence_paragraph_ids'),usage.get('episode_ids'))
    if any(rows is not None and (not isinstance(rows,list) or any(not isinstance(ref,str) for ref in rows))
           for rows in declared):
        return None
    evidence=sorted(set(declared[0] or [])|set(declared[1] or []))
    name=_place_key(item['name'])
    if not name:return None
    valid_refs={}
    for target in targets:
        if _place_key(target['place'])!=name or target['reusable_asset_ids']:continue
        episode=target['episode_id']
        for ref in target['source_evidence_ids']:
            evidence_episode,paragraph=ref.split(':',1)
            headings=_heading_places(sources.get(episode,{}).get(paragraph,{}),sources.get(episode))
            if episode==evidence_episode and name in {_place_key(label) for label in headings}:
                valid_refs[ref]=episode
    if not evidence or not set(evidence)<=valid_refs.keys():return None
    episodes=sorted({valid_refs[ref] for ref in evidence})
    if declared[2] and set(declared[2])!=set(episodes):return None
    if not declared[2]:usage['episode_ids']=episodes
    if not declared[1]:usage['evidence_paragraph_ids']=evidence
    design['usage_rules']=usage
    return {**item,'definition':design}


def salvage_completed_patch(request, raw):
    """Keep only independently proven new assets from a complete, failed reply."""
    from collections import Counter
    from .catalog_scope_evidence import _place_key
    from .missing_look import _source_blocks, look_options

    scope=request.get('catalog_coverage_repair') or {}
    target_ids=set(scope.get('missing_look_ids') or [])
    facts=(scope.get('evidence_policy') or {}).get('model_facts') or {}
    locations=facts.get('location_scope_targets') or []
    if request.get('catalog_patch_contract')!=CONTRACT or not (target_ids or locations):
        return None
    try:
        before=request['candidate_before_patch']
        assets=_asset_rows(before['new_assets'])
        missing=target_ids-{aid for aid,options in look_options(before['new_assets']).items() if options}
        original_payload=request['original_request']['payload']
        sources=_source_blocks(original_payload['confirmed_sources'])
        technical_issues={issue.get('asset_id'):issue for issue in request['payload']['technical_issues']
                          if issue.get('code')=='MISSING_LOOK'}
        obj,_=decode_response(raw)
        if request.get('catalog_review_contract') and isinstance(obj,dict):obj.pop('coverage_decisions',None)
        recognized=request.get('catalog_patch_protocol')
        if recognized in (ID_PROTOCOL,LEGACY_ID_PROTOCOL):
            obj=_project_speaker_bindings(request,obj,[],partial=True)
            if set(obj)!=_id_response_keys(recognized,scope) or any(not isinstance(rows,list) for rows in obj.values()):
                return None
            all_rows=obj['asset_changes']
            eligible=all_rows
        elif recognized is None:
            if set(obj)!={'new_asset_operations','existing_update_operations'} or any(not isinstance(rows,list) for rows in obj.values()):
                return None
            all_rows=[]
            eligible=[]
            for op in obj['new_asset_operations']:
                if not isinstance(op,dict) or not isinstance(op.get('replacement'),list):continue
                rows=op['replacement']
                all_rows.extend(rows)
                index=op.get('start_index')
                if set(op)=={'start_index','delete_count','replacement'} and type(index) is int and 0<=index<=len(assets) and type(op['delete_count']) is int and op['delete_count']==0:
                    eligible.extend(rows)
        else:
            return None
    except (KeyError,TypeError,ValueError,AttributeError):
        return None
    counts=Counter(row['asset_id'] for row in all_rows if isinstance(row,dict) and isinstance(row.get('asset_id'),str))
    kept=[]
    for row in eligible:
        try:
            from .catalog_evidence import normalize_catalog_evidence
            decoded,_,invalid=normalize_catalog_evidence({'new_assets':[_decode_patch_row(row)]},
                                                        original_payload['confirmed_sources'])
            if invalid:continue
            item=decoded['new_assets'][0]
            aid=item.get('asset_id')
            kind=item.get('asset_type')
            if (aid in assets or counts.get(aid)!=1 or not isinstance(item.get('name'),str)
                    or not item['name'].strip() or kind not in ('LOOK','LOCATION')):
                continue
            if kind=='LOCATION':
                item=_verified_location_addition(item,locations,sources)
                if item is None:continue
            else:
                owner=item.get('parent_asset_id')
                if owner not in missing:continue
                issue=technical_issues[owner]
                episodes=set(issue['episode_ids'])
                fields,_=_scope_delta({},item)
                evidence=fields['evidence']|fields['evidence_paragraph_ids']
                valid_refs={ref for ref in issue['source_evidence_ids'] if ':' in ref and
                            ref.split(':',1)[1] in sources.get(ref.split(':',1)[0],{})}
                if not evidence&valid_refs or fields['episode_ids']-episodes or any(ref.split(':',1)[0] not in episodes for ref in evidence):
                    continue
            trial={**before,'new_assets':before['new_assets']+[item]}
            _validate_coverage_patch(before,trial,scope)
        except (KeyError,TypeError,ValueError,AttributeError):
            continue
        kept.append(item)
    def design_target(row):
        kind=row['asset_type']
        return kind,row['parent_asset_id'] if kind=='LOOK' else _place_key(row['name'])
    # A failed reply cannot resolve competing designs for the same target.
    target_counts=Counter(design_target(row) for row in kept)
    independent=[row for row in kept if target_counts[design_target(row)]==1]
    if not independent:return None
    candidate=copy_data(before)
    candidate['new_assets'].extend(independent)
    return candidate
