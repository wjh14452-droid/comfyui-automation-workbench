"""Rebind an unambiguous, model-reviewed LOOK to an otherwise frozen scene.

The source of truth is the catalog resolution already saved in the project.
Nothing can be reconstructed from model prose, a projected display name, or
an incomplete response. Any scene requiring a creative choice goes to the API.
"""
import copy
import json
from .continuous_text import POLICY

_SCENE_KEYS = ('scene_id','place','time_layer','return_to','source_end_id',
               'source_evidence_ids','location_refs','location_evidence','people','prop_refs')


def _bind(scene, decisions, assets):
    people={row['person_ref']:row for row in scene['people']}
    if not decisions or len(people)!=len(scene['people']):
        return None
    for decision in decisions:
        if decision.get('isolated_background'):
            from .scene_evidence import bind_background
            if not bind_background(scene,decision,assets):return None
            continue
        who=decision.get('target_person_ref') or decision.get('target_ref')
        row=people.get(who)
        if (decision.get('kind')!='MISSING_LOOK' or not row or row.get('presence_type')!='visible'
                or decision.get('source_end_id')!=scene['source_end_id']
                or not decision.get('evidence') or decision.get('verified_age_replacement')
                or decision.get('verified_namesake_replacement') or decision.get('verified_voice_replacement')
                or decision.get('text_background_person_refs') or decision.get('cast_list_only_person_refs')):
            return None
        ids=decision.get('asset_ids') or []
        if decision.get('outcome')=='not_required' and not ids and row.get('look_refs'):
            continue
        if decision.get('outcome') not in ('added','reuse') or len(ids)!=1:
            return None
        look=assets.get(ids[0],{})
        if (look.get('asset_type')!='LOOK' or look.get('parent_asset_id')!=who
                or (row.get('look_refs') and row['look_refs']!=ids)):
            return None
        row['look_refs']=list(ids)
    return {k:v for k,v in scene.items() if k in _SCENE_KEYS}


def eligible_episodes(staging):
    """Group deterministic updates apart from open casting decisions."""
    cases=(staging.get('relationship_followups') or {}).get('episodes',{})
    return {eid for eid,row in cases.items() if row.get('verified_gap_results') and
            all(d.get('kind')=='MISSING_LOOK' or d.get('isolated_background') for d in row['verified_gap_results'])}


def derive(job):
    snapshot=job.get('input_snapshot') or {}
    if (job.get('kind')!='plan_rel_batch' or snapshot.get('text_run_policy')!=POLICY
            or not job.get('request_id','').startswith('auto:') or job.get('batch_retry_of')):
        return None
    req=job['request']
    patch=req.get('relationship_scene_patch')
    if not patch or set(patch)!=set(job['batch_episode_ids']):
        return None
    staging=snapshot['planning_staging']
    frozen=staging['frozen']
    assets={a['asset_id']:a for a in frozen['catalog']}
    saved=staging.get('catalog_gap_decisions') or {}
    episodes={}
    proof=[]
    for eid,scope in patch.items():
        follow=staging['relationship_followups']['episodes'][eid]
        rows=follow.get('verified_gap_results') or ()
        selected={s['scene_id'] for s in scope['scenes']}
        if (not rows or selected!=set(follow['target_scene_ids']) or follow['source_version']!=frozen['source_versions'][eid]
                or follow['retained_entry']!=scope['retained_entry']):
            return None
        scenes=[]
        for scene in scope['scenes']:
            sid=scene['scene_id']
            decisions=[r for r in rows if r['scene_id']==sid]
            if any((r.get('source_version')!=follow['source_version'] or r['episode_id']!=eid
                    or r!=saved.get(r['gap_id'])) for r in decisions):
                return None
            row=_bind(copy.deepcopy(scene),decisions,assets)
            if row is None:return None
            scenes.append(row)
            proof.extend(r['gap_id'] for r in decisions)
        episodes[eid]={'scenes':scenes,'unresolved':[]}
    return {'raw':json.dumps({'relationships':{'episodes':episodes}},ensure_ascii=False,separators=(',',':')),
            'usage':{},'artifacts':{'provider':'local_verified_looks','catalog_gap_ids':proof}}


def validated(engine, job):
    """Use the original decoder before saving a local result. No provider intent."""
    try:
        draft=derive(job)
        if not draft:return None
        parsed=engine._parse_result(dict(job,artifacts={}),draft['raw'])
        if set(parsed['source_versions'])!=set(job['batch_episode_ids']):return None
        for eid,row in parsed['relationships']['episodes'].items():
            expected=json.loads(draft['raw'])['relationships']['episodes'][eid]['scenes']
            targets={s['scene_id'] for s in expected}
            def bindings(scenes):
                return {(s['scene_id'],p['person_ref']):p['look_refs'] for s in scenes
                        if s['scene_id'] in targets for p in s['people']}
            if bindings(row['scenes'])!=bindings(expected):return None
            for sc in expected:
                decisions=(job['input_snapshot']['planning_staging']['relationship_followups']
                           ['episodes'][eid]['verified_gap_results'])
                if not any(d['scene_id']==sc['scene_id'] and d.get('isolated_background') for d in decisions):continue
                actual=next((s for s in row['scenes'] if s['scene_id']==sc['scene_id']),{})
                if (actual.get('location_refs')!=sc['location_refs'] or
                        any(p.get('presence_type')=='visible' and p.get('location_refs')!=sc['location_refs']
                            for p in actual.get('people',()))):return None
            owned={pid for s in row['scenes'] if s['scene_id'] in targets for pid in s['source_paragraph_ids']}
            from .source_evidence_refs import local_evidence_ids
            if any(local_evidence_ids(u.get('source_evidence_ids'),eid,owned) for u in row.get('unresolved',())):
                return None
        return draft
    except (ValueError, TypeError, AttributeError, IndexError, KeyError):
        return None


def bind_exact_evidence(eid,entry,catalog,blocks,writable):
    """Full scene, visible, existing owner, exactly one design supported in the same paragraph."""
    from .source_evidence_refs import local_evidence_ids
    from .missing_look import definition
    assets={a['asset_id']:a for a in catalog}
    designs={}
    for a in catalog:
        if a.get('asset_type')=='LOOK' and a.get('parent_asset_id'):
            designs.setdefault(a['parent_asset_id'],[]).append(a)
    def anchors(item):
        usage=definition(item).get('usage_rules') or {}
        return {v for v in (item.get('evidence') or [])+(usage.get('evidence_paragraph_ids') or [])
                if isinstance(v,str) and v.startswith(eid+':')}
    proof=[]
    for scene in entry['scenes']:
        if writable is not None and scene['scene_id'] not in writable:continue
        allowed=scene['source_paragraph_ids']
        in_scene={eid+':'+pid for pid in allowed if blocks[pid]['kind'] in ('action','dialogue')}
        for person in scene['people']:
            who=person['person_ref']
            if person['presence_type']!='visible' or person['look_refs']!=[] or who not in designs:continue
            if any(h.get('kind')=='MISSING_LOOK' and h.get('target_ref')==who
                   and local_evidence_ids(h.get('source_evidence_ids') or [],eid,allowed)
                   for h in entry.get('unresolved',())):continue
            here=in_scene & anchors(assets[who])
            matches=[(a['asset_id'],sorted(anchors(a)&here)) for a in designs[who] if anchors(a)&here]
            if len(matches)!=1:continue
            look,refs=matches[0]
            person['look_refs']=[look]
            proof.append(dict(operation='bind_same_source_look',episode_id=eid,scene_id=scene['scene_id'],
                              person_ref=who,look_ref=look,source_evidence_ids=refs))
    return proof
