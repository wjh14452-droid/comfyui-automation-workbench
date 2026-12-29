"""Pass existing model issues forward; never decide story identity or missing content locally."""
import copy
import json
import re
from .response_json import closed_object_members


def terminal_relationship_truncation(job):
    diagnostic = (job.get('artifacts') or {}).get('diagnostic') or {}
    return (job.get('kind') == 'plan_rel_batch' and job.get('status') == 'FAILED'
            and job.get('send_state') == 'TERMINAL'
            and diagnostic.get('category') == 'output_truncated'
            and diagnostic.get('finish_reason') == 'length')


def closed_relationship_stream_entries(job):
    """Read only independently closed episode objects from an interrupted envelope."""
    diagnostic = (job.get('artifacts') or {}).get('diagnostic') or {}
    raw = job.get('raw') or ''
    if (job.get('kind') != 'plan_rel_batch' or job.get('status') != 'UNKNOWN'
            or diagnostic.get('category') != 'incomplete_stream'
            or diagnostic.get('http_status') != 200 or not raw):
        return None
    prefix = re.match(r'\s*\{\s*"relationships"\s*:\s*\{\s*"episodes"\s*:\s*\{',raw)
    expected = set(job.get('batch_episode_ids') or [])
    if not prefix or not expected:
        return None

    def unique_pairs(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("同一 JSON 对象内出现重复键。")
        return result

    decoder = json.JSONDecoder(object_pairs_hook=unique_pairs)
    entries = {}
    try:
        for eid,value in closed_object_members(raw,prefix.end(),expected,decoder):
            if not isinstance(value,dict) or not isinstance(value.get('scenes'),list) or not isinstance(value.get('unresolved'),list):
                return None
            entries[eid]=value
    except ValueError:
        return None
    return {'relationships':{'episodes':entries}} if entries else None


def unique_hints(hints):
    """Only remove structurally identical duplicates; distinct claims remain intact."""
    result=[];seen=set()
    for hint in hints if isinstance(hints,list) else []:
        key=json.dumps(hint,ensure_ascii=False,sort_keys=True,separators=(',',':'))
        if key not in seen:result.append(copy.deepcopy(hint));seen.add(key)
    return result


def catalog_followups(staging, frozen, episode_ids, *, ready_scenes=None, scene_decisions=None):
    previous=staging.get('frozen') or {};old={a['asset_id']:a for a in previous.get('catalog',[])}
    changed=[a['asset_id'] for a in frozen.get('catalog',[]) if old.get(a['asset_id'])!=a]
    followups=copy.deepcopy(staging.get('relationship_followups') or {'episodes':{},'changed_asset_ids':[]})
    followups['changed_asset_ids']=list(dict.fromkeys(followups.get('changed_asset_ids',[])+changed))
    wanted=set(episode_ids)
    for batch in staging.get('batches',[]):
        for eid,entry in (batch.get('relationships') or {}).get('episodes',{}).items():
            if eid in wanted and entry.get('unresolved'):
                targets=scene_scope(eid,entry,missing_hints(entry))
                if targets:
                    if ready_scenes is not None:
                        selected=set(ready_scenes.get(eid,[]))
                        targets={key:value for key,value in targets.items() if key in selected}
                        if not targets:continue
                    row={'source_version':batch['source_versions'][eid],
                        'unresolved':unique_hints([h for hs in targets.values() for h in hs]),'retained_entry':copy.deepcopy(entry),
                        'target_scene_ids':list(targets)}
                    prior_decisions=[d for d in (staging.get('catalog_gap_history') or {}).values()
                        if d.get('episode_id')==eid and d.get('scene_id') in targets
                        and d.get('source_version')==batch['source_versions'][eid]]
                    current_decisions=(scene_decisions or {}).get(eid,[])
                    indexed={}
                    for decision in [*prior_decisions,*current_decisions]:
                        refs=decision.get('target_source_evidence_ids')
                        key=(decision.get('scene_id'),decision.get('kind'),tuple(sorted(refs)),
                             decision.get('target_ref'),decision.get('unconfirmed_location_ref')) if refs else decision.get('gap_id')
                        indexed[key]=copy.deepcopy(decision)
                    if indexed:row['verified_gap_results']=list(indexed.values())
                    followups.setdefault('episodes',{})[eid]=row
                else:
                    followups.setdefault('episodes',{})[eid]={'source_version':batch['source_versions'][eid],
                        'unresolved':unique_hints(entry['unresolved'])}
    return followups


def followup_context(frozen, sources, followups):
    if not followups:return None
    versions={s['episode_id']:s['locked_version'] for s in sources} if sources else frozen.get('source_versions',{})
    episodes=[]
    for eid,row in followups.get('episodes',{}).items():
        if eid in versions and versions[eid]==row.get('source_version'):
            entry={'episode_id':eid}
            if row.get('verified_gap_results'):
                entry['verified_gap_results']=[
                    {**{k:v for k,v in item.items() if k!='evidence'},
                     'evidence':[{'source_ref':e['source_ref']} for e in item.get('evidence',[]) if isinstance(e,dict) and e.get('source_ref')]}
                    for item in row['verified_gap_results']]
            else:entry['previous_unresolved']=unique_hints(row.get('unresolved'))
            episodes.append(entry)
    if not episodes:return None
    valid={a['asset_id'] for a in frozen.get('catalog',[])}
    return {'changed_asset_ids':[aid for aid in followups.get('changed_asset_ids',[]) if aid in valid],
            'episodes':episodes}


FOLLOWUP_RULE = (
    'catalog_reconciliation_context仅含本次目录补充前的未决线索及新增或范围更新的资产编号，不是当前仍然缺失的结论。'
    'verified_gap_results是上一环节已确认且非待判断的绑定，按证据与编号直接沿用，不重做目录判断。已确认LOCATION必须列入对应scene.location_refs，并在location_evidence写其原文段落编号；人物位置按实际出镜确定。判为无需建资产时不另造身份、不硬增加临时背景引用。已确认解决的旧线索不再输出到unresolved；'
    '若verified_voice_replacement明确确认本场的出镜身份，使用visual_person_ref及其已验证LOOK。'
    '该画外身份的retired_person_ref不能借给本场画面或用来新增造型。'
    'verified_namesake_replacement表示同一称呼对应不同场次身份，本场使用已核实的visual_person_ref及visual_look_ref，移除仅适用于其他场次的retired_person_ref。'
    'verified_age_replacement给出本场明确年龄的visual_person_ref及其visual_look_ref。'
    '本场画面和该角色对白使用这套年龄身份，移除本场旧年龄的retired_person_ref，保留其原适用场次。'
    'cast_list_only_person_refs保留原场人物表，但这些人物无本场动作或台词证据，无需额外画面引用、动作、台词或造型。'
    '仍未解决的保留具体对象、现有资产为何不适用及真实来源证据，不得直接复制旧缺项列表，也不能因看见新增编号就无依据清空缺项。'
    '只输出本次要求的场次和正确引用，剧情及对白保持原文；不输出修复报告、额外核对表或重复资产目录。'
)


def relationship_conflict_review(staging, episode_ids):
    from .planning import location_conflict_candidates
    wanted=set(episode_ids);hints=[];catalog=(staging.get('frozen') or {}).get('catalog') or []
    for batch in staging.get('batches',[]):
        for eid,entry in (batch.get('relationships') or {}).get('episodes',{}).items():
            if eid not in wanted:continue
            conflicts=location_conflict_candidates(eid,entry,catalog)
            if conflicts:hints.append({'episode_id':eid,'conflicts':conflicts,
                'prior_scenes':copy.deepcopy(entry.get('scenes',[])),
                'prior_unresolved':unique_hints(entry.get('unresolved'))})
    return hints


RECHECK_RULE = (
    '\n本次一次重核提示中所有受影响集数的全部矛盾。线索只是同一原文证据已绑定地点又声明缺地点的技术矛盾，不是本地认定剧情。'
    '请对照本集完整原文、当前目录身份与证据判断：同一物理空间已有可确认引用时沿用，不重复标缺；'
    '若同段含多个可见空间，保留已正确引用的地点，只对另一个确实缺失的空间说明其区别及证据，不得因为发现一个有效地点便删除其他空间的真实缺项。'
    '确实不同或无法确认时保留未决，不借用无关地点。按本次请求与Schema的集数及场次范围输出结果，不新增资产或改写剧情对白。'
)


def add_relationship_recheck(request, staging, episode_ids):
    hints=relationship_conflict_review(staging,episode_ids)
    if {x['episode_id'] for x in hints}!=set(episode_ids):
        raise ValueError('缺少对应集数的既有场次矛盾证据。')
    request['payload']['relationship_recheck_hints']=hints
    request['system']+=RECHECK_RULE
    return request


MISSING_KINDS={'MISSING_CHARACTER','MISSING_LOOK','MISSING_LOCATION','MISSING_GROUP'}


def missing_hints(entry):
    return [x for x in unique_hints(entry.get('unresolved'))
            if isinstance(x,dict) and x.get('kind') in MISSING_KINDS]


def scene_scope(eid,entry,hints):
    """Locate gaps by frozen paragraphs, never by a guessed place or identity."""
    if not hints:
        return {}
    from .source_evidence_refs import local_evidence_ids
    scenes=entry.get('scenes') or []
    ordered=[]
    by_paragraph={}
    for i,scene in enumerate(scenes):
        for pid in scene.get('source_paragraph_ids',[]):
            ordered.append(pid)
            by_paragraph.setdefault(pid,[]).append(i)
    targets={}
    for hint in hints:
        refs=hint.get('source_evidence_ids') or []
        if not refs:raise ValueError(f'{eid} 的目录缺项没有原文编号，无法安全定位场次。')
        matched=set()
        expanded=[]
        for ref in refs:
            local=ref.removeprefix(eid+':') if isinstance(ref,str) else None
            if local in by_paragraph:
                matched.update(by_paragraph[local])
                expanded.append(ref)
                continue
            resolved=local_evidence_ids([ref],eid,ordered)
            if not resolved:raise ValueError(f'{eid} 的目录缺项引用超出已保存场次，无法安全补缺。')
            matched.update(i for pid in resolved for i in by_paragraph[pid])
            # Retain the entire claim for cross-scene group continuity. The
            # gap writer can now intersect these exact IDs with each scene.
            expanded.extend(eid+':'+pid if ':' in ref else pid for pid in resolved)
        if expanded!=refs:
            hint={**hint,'source_evidence_ids':list(dict.fromkeys(expanded))}
        for i in sorted(matched):
            targets.setdefault(scenes[i]['scene_id'],[]).append(hint)
    return targets


def gap_counts(batches):
    from .planning_batches import digest
    counts={}
    for batch in batches:
        for eid,entry in batch['relationships']['episodes'].items():
            for sid,hints in scene_scope(eid,entry,missing_hints(entry)).items():
                # A stable scene/type bucket counts independent claims.
                # Rewording or adding an ID cannot restart that bucket.
                scene=next(s for s in entry['scenes'] if s['scene_id']==sid)
                for hint in hints:
                    anchor=[eid,batch['source_versions'][eid],scene['source_end_id'],hint['kind']]
                    # Group progress by scene/kind, independent of model labels.
                    key=digest(anchor)[:24]
                    row=counts.setdefault(key,{'episode_id':eid,'scene_id':sid,'kind':hint['kind'],'count':0})
                    row['count']+=1
    return counts


def narrowed_catalog_sources(sources,hints):
    indexed={row['episode_id']:row for row in hints if row['scene_context_scope']=='matched'}
    if set(indexed)!={row['episode_id'] for row in sources}:return None
    result=[]
    for source in sources:
        ids={pid for s in indexed[source['episode_id']]['source_linked_scenes'] for pid in s['source_paragraph_ids']}
        blocks=[b for b in source['draft']['blocks'] if b['id'] in ids]
        if not blocks or {b['id'] for b in blocks}!=ids:raise ValueError('目录缺项场次与冻结原文不一致。')
        result.append({**source,'draft':{'blocks':blocks}})
    return result


def scene_patch_request(sources,followups):
    episodes=(followups or {}).get('episodes',{})
    result=[];scope={}
    for source in sources:
        eid=source['episode_id'];row=episodes.get(eid) or {}
        entry=row.get('retained_entry')
        if (not entry or source['locked_version']!=row.get('source_version')
                or not row.get('target_scene_ids')):
            result.append(source);continue
        targets=set(row['target_scene_ids'])
        scenes=[s for s in entry['scenes'] if s['scene_id'] in targets]
        ids={pid for s in scenes for pid in s['source_paragraph_ids']}
        blocks=[b for b in source['draft']['blocks'] if b['id'] in ids]
        if len(scenes)!=len(targets) or {b['id'] for b in blocks}!=ids:
            raise ValueError(f'{eid} 的返修范围与冻结原文不一致。')
        scope[eid]={'scenes':scenes,'retained_entry':entry}
        result.append({**source,'draft':{'blocks':blocks}})
    return result,scope


def limit_patch_fields(scope,context):
    """Derive the write set from the workbench's frozen decisions, never from model text."""
    for row in (context or {}).get('episodes',[]):
        eid=row['episode_id']
        if eid not in scope:continue
        patch=scope[eid]
        for sc in patch['scenes']:
            sid=sc['scene_id']
            decisions=[d for d in row.get('verified_gap_results',[]) if d.get('episode_id')==eid
                       and d.get('scene_id')==sid and d.get('outcome') in ('reuse','added','not_required')
                       and d.get('source_end_id',sc.get('source_end_id'))==sc.get('source_end_id')]
            if not decisions:continue
            people=set();looks=set();locations=False;retired=set()
            for d in decisions:
                if d['kind']=='MISSING_LOCATION':
                    locations=True
                    continue
                if d['kind']=='MISSING_LOOK':
                    who=d.get('target_person_ref') or d.get('target_ref')
                    if who:looks.add(who)
                else:
                    people.update(d.get('asset_ids') or ())
                for field in ('verified_namesake_replacement','verified_voice_replacement','verified_age_replacement'):
                    change=d.get(field) or {}
                    if change.get('retired_person_ref'):retired.add(change['retired_person_ref'])
                    if change.get('visual_person_ref'):people.add(change['visual_person_ref'])
                retired.update(d.get('text_background_person_refs') or [])
                people.update(d.get('cast_list_only_person_refs') or [])
            patch.setdefault('field_scope',{})[sid]=dict(people=sorted(people),looks=sorted(looks),
                                                        locations=locations,retired=sorted(retired))
    return scope


def _scoped_scene(base, edited, mask):
    # The wire requires full rows even when the model is only fixing one LOOK.
    # Project only authorized fields before validating the resulting references.
    scene=copy.deepcopy(base)
    if mask['locations']:
        for key in ('location_refs','location_evidence'):
            if key in edited:scene[key]=copy.deepcopy(edited[key])
    incoming={}
    for person in edited.get('people',[]):
        key=person['person_ref']
        if key in incoming:
            if incoming[key]!=person:raise ValueError('同场同一人物的返修结果互相冲突。')
            continue
        incoming[key]=person
    result=[]
    for prior in scene.get('people',[]):
        key=prior['person_ref']
        change=incoming.pop(key,None)
        if key in mask['retired'] and not change:continue
        if change:
            if key in mask['people'] and (prior.get('presence_type')=='mentioned' or
                    change.get('presence_type')=='mentioned' or not prior.get('look_refs')):
                prior=copy.deepcopy(change)
            elif key in mask['looks']:
                prior['look_refs']=copy.deepcopy(change.get('look_refs',[]))
            if mask['locations'] and prior.get('presence_type')=='visible':
                prior['location_refs']=copy.deepcopy(change.get('location_refs',[]))
        result.append(prior)
    result.extend(copy.deepcopy(row) for key,row in incoming.items() if key in mask['people'])
    scene['people']=result
    return scene


def merge_scene_patch(response,scope):
    """Reinsert just the selected wire rows before full original-source validation."""
    from .source_evidence_refs import local_evidence_ids
    response=copy.deepcopy(response)
    entries=response['relationships']['episodes']
    for eid,patch in scope.items():
        original=patch['retained_entry'];expected={s['scene_id']:s for s in patch['scenes']}
        received=entries[eid]
        rows=received['scenes'];changes={s['scene_id']:s for s in rows}
        if len(rows)!=len(expected) or set(changes)!=set(expected):
            raise ValueError(f'{eid} 返修只允许返回指定场次，各场恰好一次。')
        ids={pid for s in expected.values() for pid in s['source_paragraph_ids']}
        ordered=[pid for s in original['scenes'] for pid in s['source_paragraph_ids']]
        for sid,scene in changes.items():
            boundary=expected[sid]
            if scene.get('source_end_id')!=boundary['source_end_id']:
                raise ValueError(f'{eid} {sid} 返修不得更改已经保存的场界。')
            refs=scene.get('source_evidence_ids',[])
            if not isinstance(refs,list) or not all(
                    local_evidence_ids([ref],eid,boundary['source_paragraph_ids']) for ref in refs):
                raise ValueError(f'{eid} {sid} 返修证据超出该场冻结原文。')
            mask=patch.get('field_scope',{}).get(sid)
            if mask is not None:
                changes[sid]=_scoped_scene(boundary,scene,mask)
            elif 'prop_refs' in boundary:
                scene['prop_refs']=copy.deepcopy(boundary['prop_refs'])
        for hint in received['unresolved']:
            if not isinstance(hint,dict):raise ValueError(f'{eid} 返修缺项必须为对象。')
            refs=hint.get('source_evidence_ids') or []
            resolved=[local_evidence_ids([ref],eid,ordered) for ref in refs]
            if not resolved or any(not parts or not ids.issuperset(parts) for parts in resolved):
                raise ValueError(f'{eid} 返修缺项的原文编号超出受影响场次。')
        old=[]
        for hint in original.get('unresolved',[]):
            refs=hint.get('source_evidence_ids') or [] if isinstance(hint,dict) else []
            if not refs:
                old.append(copy.deepcopy(hint));continue
            # A claim can span multiple scenes. Only the untouched source
            # references survive this patch, not the already verified half.
            remaining=[]
            for ref in refs:
                parts=local_evidence_ids([ref],eid,ordered)
                if ids.isdisjoint(parts):
                    remaining.append(ref)
                else:
                    remaining.extend(eid+':'+pid if ':' in ref else pid for pid in parts if pid not in ids)
            if remaining:old.append({**copy.deepcopy(hint),'source_evidence_ids':remaining})
        entries[eid]={'scenes':[changes.get(s['scene_id'],s) for s in original['scenes']],
                      'unresolved':unique_hints(old+received['unresolved'])}
    return response


def restore_untouched(result,scope):
    for eid,patch in scope.items():
        if eid not in result['source_versions']:continue
        targets={s['scene_id'] for s in patch['scenes']}
        entry=result['relationships']['episodes'][eid]
        old=patch['retained_entry']['scenes']
        current={s['scene_id']:s for s in entry['scenes']}
        entry['scenes']=[current[s['scene_id']] if s['scene_id'] in targets else copy.deepcopy(s) for s in old]


SCENE_PATCH_RULE=(
    'relationship_scene_patch列出的集只返回指定scene_id和这些场次尚未解决的unresolved，每场恰好一条。'
    '严格沿用指定场次的source_end_id、place、时间层、return_to和prop_refs。返回完整场次，未授权字段照抄。'
    '按已确认目标只更新对应人物、其造型或地点及相关站位。只补造型时不改人物动作，只补地点时不换人换装。'
    '场次证据只从该场source_paragraph_ids取值；每个缺项均引用本次受影响场次的真实段落。未列出补缺场次的集正常返回全部场次。'
)
