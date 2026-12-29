"""Validate bounded receipt pages and publish independently verifiable, complete scenes."""

from .catalog_gap_closure import active_page, binding_context, issue, targets, undecided, scene_signature
from .catalog_task_contract import CatalogValidationError


def wire_rows(obj, wanted):
    if not isinstance(obj,dict) or set(obj)!={'gap_results','new_assets','existing_updates'}:
        raise issue('GAP_RESULTS_REQUIRED','目录补缺回执缺少逐项结果或含未知根字段。')
    for field in ('new_assets','existing_updates'):
        if not isinstance(obj[field],list) or any(not isinstance(a,dict) or
                not isinstance(a.get('asset_id'),str) for a in obj[field]):
            raise issue('GAP_DELTA_SHAPE',field+' 需要可定位的资产编号。')
    rows=obj['gap_results']
    if not isinstance(rows,dict) or not set(rows)<=wanted.keys():
        raise issue('GAP_SCOPE','缺项结果须按本次请求编号返回。')
    return rows


def parse_scope(engine,job,items,wire):
    req=job['request'].copy()
    req.pop('catalog_gap_scene_policy')
    req['payload']={**req['payload'],'gap_targets':list(items.values())}
    try:
        return engine._parse_decoded_result({**job,'request':req},None,wire,1)
    except (KeyError,TypeError,AttributeError,IndexError) as exc:
        # Distinguish malformed model rows from an internal programming error.
        # Validate only the affected asset schema, without covering up a
        # decoder defect on input that really conforms to it.
        from .catalog_wire_audit import conforms
        schema=req['response_format']['json_schema']['schema']
        for field in ('new_assets','existing_updates'):
            item=schema['properties'][field].get('items')
            for row in wire[field]:
                if item and conforms(row,item,schema)=='shape_mismatch':
                    raise issue('GAP_ASSET_SHAPE',f"{field} 的 {row['asset_id']} 字段结构不符合本次请求。",
                                asset_id=row['asset_id']) from exc
        raise


def combine(previous,current):
    wire={'gap_results':{**previous.get('gap_results',{}),**current['gap_results']}}
    if set(previous.get('gap_results',{})) & current['gap_results'].keys():
        raise issue('GAP_PAGE_OVERLAP','同一场的分页重复返回已确认的编号。')
    additions={}
    for part in (previous,current):
        seen=set()
        for asset in part.get('new_assets',[]):
            aid=asset['asset_id']
            if aid in seen or (aid in additions and asset!=additions[aid]):
                raise issue('GAP_PAGE_ASSET_CONFLICT',f'新增资产 {aid} 重复或与前页定义冲突。')
            seen.add(aid)
            additions[aid]=asset
    wire['new_assets']=list(additions.values())
    # Existing scope updates are additive. The ordinary catalog decoder
    # validates each row and merges them according to the asset's type.
    wire['existing_updates']=[*previous.get('existing_updates',[]),*current.get('existing_updates',[])]
    return wire


def accept_window(engine,job,window,items,wire):
    staging=job['input_snapshot']['planning_staging']
    all_targets=undecided(staging,targets(staging,[window['scene'][0]]))
    scope={gid:t for gid,t in all_targets.items() if [t['episode_id'],t['scene_id']]==window['scene']}
    if (sorted(scope)!=window['scope'] or scene_signature(scope)!=window['context_hash']
            or ('binding_context' in window and window['binding_context']!=binding_context(scope))
            or staging['frozen'].get('catalog_sha256')!=window['catalog_hash']):
        raise issue('GAP_PAGE_STALE','分页依据的冻结目录或场次范围已变化。')
    old=active_page(staging,all_targets).get('wire',{})
    wire=combine(old,wire)
    covered=set(old.get('gap_results',{}))|items.keys()
    expected={gid:t for gid,t in scope.items() if gid in covered}
    result=parse_scope(engine,job,expected,wire)
    if covered==scope.keys():return result
    # Store only material that survived the ordinary validation. Never expose
    # the provisional catalog or start a scene rebind before the last page.
    proof=result['catalog_gap_resolution']
    for field,accepted in [('new_assets','accepted_new_ids'),('existing_updates','accepted_update_ids')]:
        keep=set(proof[accepted])
        wire[field]=[a for a in wire[field] if a['asset_id'] in keep]
    return {'catalog_gap_page':{**window,'wire':wire},
            'catalog_coverage':{'pending_count':len(scope)-len(covered),'resolved_count':0,
                                'staged_count':len(covered),'complete':False,'error_count':0}}


def accept(engine,job,wire):
    req=job['request']
    items={t['gap_id']:t for t in req['payload']['gap_targets']}
    rows=wire_rows(wire,items)
    if req.get('catalog_gap_window'):
        return accept_window(engine,job,req['catalog_gap_window'],items,wire)
    # An indivisible batch cannot publish a subset. Retain the original
    # per-gap exceptions and never validate N subsets just to discard them.
    from .text_atomic import POLICY
    from .continuous_text import enabled
    if job.get('batch_policy')==POLICY and not enabled(job):
        return parse_scope(engine,job,items,wire)
    try:
        return parse_scope(engine,job,items,wire)
    except ValueError:
        groups={}
        for gid,t in items.items():
            groups.setdefault((t['episode_id'],t['scene_id']),set()).add(gid)
        if len(groups)<2:raise
    # Sharing a newly defined asset requires the scene proving its creation.
    # An update claimed by several scenes has no separable per-scene delta.
    # Validate such dependencies together, even when the wire order differs.
    def claims(gid):
        row=rows.get(gid)
        if not isinstance(row,dict) or not isinstance(row.get('asset_ids'),list):return set()
        return {aid for aid in row['asset_ids'] if isinstance(aid,str)}
    scene_refs={scene:set().union(*(claims(gid) for gid in gids)) for scene,gids in groups.items()}
    new_ids={a['asset_id'] for a in wire['new_assets']}
    updated={a['asset_id'] for a in wire['existing_updates']}
    owners={}
    for scene,gids in groups.items():
        for gid in gids:
            if isinstance(rows.get(gid),dict) and rows[gid].get('outcome')=='added':
                for aid in claims(gid)&new_ids:owners.setdefault(aid,set()).add(scene)
    def dependencies(scene,passed):
        selected=passed|{scene};pending=[scene]
        while pending:
            current=pending.pop()
            for aid in scene_refs[current]:
                providers=owners.get(aid,set())
                linked=set() if selected & providers else providers
                if aid in updated:
                    linked=linked|{s for s,refs in scene_refs.items() if aid in refs}
                pending.extend(linked-selected)
                selected.update(linked)
        return selected
    passed=set();failures={};result=None
    # A later valid creator can satisfy an earlier failed consumer. Retry a
    # subset only after its set of candidate scenes has actually changed.
    failed_subsets={}
    while True:
        previous=len(passed)
        for scene in groups:
            if scene in passed:continue
            trial=dependencies(scene,passed)
            attempt=frozenset(trial)
            if attempt in failed_subsets:
                failures[scene]=failed_subsets[attempt]
                continue
            gids=set().union(*(groups[s] for s in trial))
            aids=set().union(*(scene_refs[s] for s in trial))
            subset={gid:t for gid,t in items.items() if gid in gids}
            scoped={'gap_results':{gid:v for gid,v in rows.items() if gid in gids},
                    **{key:[a for a in wire[key] if a['asset_id'] in aids] for key in ('new_assets','existing_updates')}}
            try:
                candidate=parse_scope(engine,job,subset,scoped)
            except ValueError as exc:
                failures[scene]=failed_subsets[attempt]=exc
            else:
                passed=trial;result=candidate
        if len(passed)==previous or len(passed)==len(groups):break
    issues=[]
    for scene,gids in groups.items():
        if scene in passed:continue
        err=failures[scene]
        specific={i.get('gap_id'):i for i in getattr(err,'issues',[]) if i.get('gap_id') in gids}
        for gid in sorted(gids):
            t=items[gid];item=specific.get(gid)
            reason=item['message'] if item else ('同场或所依赖场次未完整通过：'+str(err)[:420])
            issues.append({'code':(item or {}).get('code','GAP_SCENE_INCOMPLETE'),'gap_id':gid,
                'episode_id':t['episode_id'],'scene_id':t['scene_id'],'kind':t['kind'],'message':reason})
    if result is None:raise CatalogValidationError('gap_reconcile',issues,'retry_batch')
    proof=result['catalog_gap_resolution']
    proof['rejected'].extend(issues)
    for item in issues:
        proof['feedback'][item['gap_id']]=item['message']
        proof['results'].append({**item,'outcome':'unresolved','asset_ids':[],'evidence':[],'reason':item['message']})
    proof['quarantined_new_ids']=sorted(new_ids-set(proof['accepted_new_ids']))
    proof['quarantined_update_ids']=sorted(updated-set(proof['accepted_update_ids']))
    return result
