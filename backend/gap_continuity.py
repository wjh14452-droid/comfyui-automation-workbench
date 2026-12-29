"""Context for resolving wardrobe gaps in repeated and replayed scenes."""


def anchor(target):
    owner=target.get('verified_speaker_ref') or target.get('target_person_ref')
    return target['gap_id']+(':'+owner if owner else '')


def progress_for(flow,targets):
    """Carry only matching, versioned source decisions across a worker upgrade."""
    from .catalog_gap_closure import BATCH_POLICY
    previous=flow.get('catalog_gap_progress') or {}
    result=previous if flow.get('catalog_gap_batch_policy')==BATCH_POLICY else {}
    for target in targets:
        key=anchor(target)
        if key in result:continue
        legacy=target.get('legacy_gap_id')
        # A newly confirmed speaker/performer has never been tried under
        # this identity. A bare pre-binding gap ID cannot consume its budget.
        suffix=key[len(target['gap_id']):]
        old=previous.get(key) or (legacy and previous.get(legacy+suffix))
        if (isinstance(old,dict) and type(old.get('attempts')) is int and old['attempts']>=0
                and all(old.get(k,target[k])==target[k] for k in ('episode_id','scene_id','kind'))):
            result[key]={**old,'count':old.get('count',1)}
    return result


def history(project,targets,sources):
    """Read-only context from verified earlier scenes, never new evidence IDs."""
    staging=project.get('planning_staging') or {}
    frozen=staging.get('frozen') or {}
    grouped={}
    for batch in staging.get('batches',()):
        for eid,row in (batch.get('relationships') or {}).get('episodes',{}).items():
            if ((batch.get('source_versions') or {}).get(eid) and
                    batch['source_versions'][eid]==(frozen.get('source_versions') or {}).get(eid)):
                for sc in row['scenes']:
                    grouped[eid,sc['scene_id']]=sc
    selected={}
    for target in targets:
        who=target.get('target_person_ref')
        if target['kind']!='MISSING_LOOK' or not who:continue
        eid=target['episode_id']
        sc=grouped.get((eid,target['scene_id']),{})
        person=next((r for r in sc.get('people',()) if r['person_ref']==who),{})
        places=set(person.get('location_refs') or target.get('current_location_refs') or ())
        if not places:continue
        matches=[]
        for (other,sid),scene in sorted(grouped.items()):
            if other>=eid:continue
            for row in scene.get('people',()):
                if (row['person_ref']!=who or row['presence_type']!='visible' or not row.get('look_refs')
                        or not places.intersection(row.get('location_refs') or scene.get('location_refs') or ())):
                    continue
                matches.append((other,sid,scene,row))
        if matches:selected[target['gap_id']]=matches[-3:]
    if not selected:return {}
    keep={eid for rows in selected.values() for eid,*_ in rows}
    by_episode={s['episode_id']:s['draft']['blocks'] for s in sources(project,keep)}
    output={}
    for gid,rows in selected.items():
        for eid,sid,sc,row in rows:
            owned=set(sc.get('source_paragraph_ids') or sc.get('source_evidence_ids') or ())
            actions=[r['text'].strip()[:140] for r in by_episode.get(eid,())
                     if r['id'] in owned and r['kind']=='action']
            output.setdefault(gid,[]).append(dict(episode=eid,scene=sid,place=sc.get('place'),
                person_ref=row['person_ref'],look_refs=row['look_refs'],presence=row.get('presence_rule',''),
                actions=actions[:6]))
    return output


RULE=(
    '补缺中的原文事实与制作设计分开判断。本人确实出镜且原稿未指定换装时，选择本人贴合当前身份、原稿剧情阶段、地点与活动的既有基础造型作制作参考，'
    '无需原稿再次描写衣服，禁止用当前日常默认装覆盖其他阶段的明确造型，勿把制作选择声称为原稿事实。'
    'LOOK_A为常规设计时，原集数和起止事件记录的是已使用范围。首次用于特定活动的普通西装等并非礼服专用，适合本场即可reuse，'
    '需要扩大使用范围时按本场出镜证据追加existing_updates。不得仅因跨场合、缺少本集编号或衣着未说明而新增造型或判为未决。'
    '明确的礼服、制服、专用装、乔装和原文指定的换装遵守实际场合。'
    'same_place_history是同人同地点已确认的早先出镜，仅读取用于对照。回放、录影或旧照片能确认是同一事件时匹配当时造型，'
    '同人同地本身不足以认定是同一事件。证据仍只选本次gap_targets允许的本场编号。'
)


def attach(request,project,sources):
    payload=request['payload']
    targets=payload.get('gap_targets') or []
    if not any(r.get('kind')=='MISSING_LOOK' for r in targets):return
    request['system']+='\n'+RULE
    prior=history(project,targets,sources)
    if prior:payload['same_place_history']=prior
