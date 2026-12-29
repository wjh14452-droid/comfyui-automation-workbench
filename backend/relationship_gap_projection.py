"""Project already accepted catalog decisions into the same locked scenes.

No story facts or identity guesses are made here. A verified catalog
location must not be removed merely because the next model response omitted
a redundant location_evidence field.
"""
from collections import defaultdict
import re

from .missing_look import _source_blocks
from .source_evidence_refs import local_evidence_ids


def apply(relationships,sources,catalog,context):
    if not context:return []
    by_id={a['asset_id']:a for a in catalog}
    source=_source_blocks(sources)
    audit=[]
    for row in context.get('episodes',[]):
        eid=row.get('episode_id')
        entry=relationships.get('episodes',{}).get(eid)
        if not entry:continue
        groups=defaultdict(list)
        for decision in row.get('verified_gap_results',[]):
            if decision.get('episode_id')==eid and decision.get('outcome') in ('added','reuse','not_required'):
                groups[decision.get('scene_id')].append(decision)
        for scene in entry.get('scenes',[]):
            decisions=groups.get(scene.get('scene_id'),[])
            if not decisions:continue
            allowed=scene.get('source_paragraph_ids') or []
            def evidence(decision):
                return set(local_evidence_ids([p.get('source_ref') for p in decision.get('evidence',[]) if isinstance(p,dict)],eid,allowed))
            locs=defaultdict(set);persons=defaultdict(set)
            for d in decisions:
                if d.get('isolated_background'):
                    from .scene_evidence import bind_background
                    if not bind_background(scene,d,by_id):
                        raise ValueError('已确认的独立背景与本场原文范围不一致。')
                if d.get('outcome')=='not_required' and d.get('text_background_person_refs'):
                    from .missing_look import definition
                    proven=set(d['text_background_person_refs'])
                    removed=[p for p in scene.get('people',[]) if p.get('person_ref') in proven
                        and p.get('presence_type')=='visible' and (definition(by_id.get(p['person_ref'],{})).get('crowd_reference') is True
                        or definition(by_id.get(p['person_ref'],{})).get('group_visual_policy'))]
                    if removed:
                        scene['people']=[p for p in scene.get('people',[]) if p not in removed]
                        audit.append({'code':'verified_text_background_projection','episode_id':eid,'scene_id':scene.get('scene_id'),
                                      'person_refs':[p['person_ref'] for p in removed]})
                listed = set(d.get('cast_list_only_person_refs') or ())
                if listed:
                    for person in scene['people']:
                        if person.get('person_ref') in listed:
                            person.update(presence_type='mentioned',look_refs=[],location_refs=[],
                                          presence_rule='保留原场人物表，原稿未给这个角色分配本场动作或台词。')
                    entry['unresolved'] = [h for h in entry.get('unresolved',[]) if not (
                        h.get('kind') == 'MISSING_LOOK' and h.get('target_ref') in listed and
                        set(local_evidence_ids(d.get('target_source_evidence_ids') or [],eid,allowed)) &
                        set(local_evidence_ids(h.get('source_evidence_ids') or [],eid,allowed)))]
                    audit.append({'code':'verified_cast_list_only_projection','episode_id':eid,
                                  'scene_id':scene.get('scene_id'),'person_refs':sorted(listed)})
                age_replacement = d.get('verified_age_replacement')
                namesake = d.get('verified_namesake_replacement')
                replacement = namesake or age_replacement or d.get('verified_voice_replacement') or {}
                if replacement:
                    obsolete = replacement.get('retired_person_ref')
                    current = replacement.get('visual_person_ref')
                    expected_look = replacement.get('visual_look_ref')
                    if any(person.get('person_ref') == current and person.get('presence_type') == 'visible'
                           and person.get('look_refs') and (not expected_look or expected_look in person['look_refs'])
                           for person in scene['people']):
                        scene['people'] = [person for person in scene['people'] if not (
                            person.get('person_ref') == obsolete and person.get('presence_type') == 'visible')]
                        audit.append({'code':('verified_namesake_replacement_projected' if namesake else 'verified_age_replacement_projected' if age_replacement else 'verified_voice_replacement_projected'),'episode_id':eid,
                                      'scene_id':scene['scene_id'],**replacement})
                ids=d.get('asset_ids') or []
                refs=evidence(d)
                if len(ids)==1 and by_id.get(ids[0],{}).get('asset_type')=='LOCATION':
                    # Only an actually depicted location (not a dialogue
                    # mention) can supply the second physical space.
                    valid={r for r in refs if source.get(eid,{}).get(r,{}).get('kind') in ('action','narration','scene')}
                    if valid:locs[ids[0]].update(valid)
                for aid in ids:
                    if by_id.get(aid,{}).get('asset_type')=='CHARACTER':
                        persons[aid].update(refs)
            if not locs:continue
            location_refs=scene.setdefault('location_refs',[])
            if not isinstance(location_refs,list):continue
            existing=scene.setdefault('location_evidence',[])
            if not isinstance(existing,list):continue
            supplied={r.get('location_ref'):r for r in existing if isinstance(r,dict)}
            for aid,refs in locs.items():
                already=aid in location_refs
                if not already:location_refs.append(aid)
                evidence_row=supplied.get(aid)
                if evidence_row is None:
                    evidence_row={'location_ref':aid,'source_evidence_ids':[]};existing.append(evidence_row)
                old=evidence_row.get('source_evidence_ids') or []
                evidence_row['source_evidence_ids']=list(dict.fromkeys([*old,*sorted(refs)]))
                # Join only an independently verified person identity in the
                # exact same physical-space evidence; never guess other actors.
                owners=[]
                for person in scene.get('people',[]):
                    who=person.get('person_ref')
                    shared=refs & persons.get(who,set())
                    if person.get('presence_type')!='visible' or not shared:continue
                    if not any(sum(r in rset for rset in locs.values())==1 for r in shared):continue
                    places=person.setdefault('location_refs',[])
                    if isinstance(places,list) and aid not in places:places.append(aid);owners.append(who)
                # Do not erase a different unresolved space from the same
                # paragraph. An explicit old ID is a precise stale claim.
                unresolved=entry.get('unresolved')
                if isinstance(unresolved,list):
                    entry['unresolved']=[h for h in unresolved if not (
                        isinstance(h,dict) and h.get('kind')=='MISSING_LOCATION' and re.search(r'(?<![A-Za-z0-9_])'+re.escape(aid)+r'(?![A-Za-z0-9_])',str(h.get('description') or ''))
                        and refs.intersection(local_evidence_ids(h.get('source_evidence_ids') or [],eid,allowed)))]
                audit.append({'code':'verified_catalog_location_projection','episode_id':eid,'scene_id':scene.get('scene_id'),
                    'location_ref':aid,'source_evidence_ids':sorted(refs),'was_present':already,'person_refs_added':owners})
    return audit

def remove_unneeded_background_bindings(relationships,sources,catalog,*,scene_scope=None):
    """Honor the model's explicit text-background choice without borrowing
    a different episode/event crowd ID. Keep all original scene paragraphs.
    """
    from .missing_look import definition
    from .missing_look import _source_blocks
    from .catalog_scope_evidence import _person_names
    by_id={a['asset_id']:a for a in catalog};audit=[]
    blocks=_source_blocks(sources)
    for eid,entry in relationships.get('episodes',{}).items():
        for scene in entry.get('scenes',[]):
            if eid in (scene_scope or {}) and scene.get('scene_id') not in scene_scope[eid]:continue
            people=scene.get('people',[])
            kept=[]
            for p in people:
                d=definition(by_id.get(p.get('person_ref'),{}))
                rule=str(p.get('presence_rule') or '')
                scope=(d.get('usage_rules') or {}).get('episode_ids')
                # A visible empty LOOK on an anonymous crowd from a different
                # event, plus an explicit no-independent-role/text-only
                # declaration, is not a stable reference. Never remove an
                # individual speaker or a group within its known scope.
                explicit=bool(re.search(r'无(?:个人|独立)对白(?:或|、|且无|和无)(?:独立)?(?:戏份|动作)|无需稳定参考|仅作临时背景|文字背景',rule))
                if (not explicit and p.get('presence_type')=='visible' and p.get('look_refs')==[] and
                        d.get('crowd_reference') is True and isinstance(scope,list) and scope and eid not in scope):
                    # A crowd which only passes by, watches or murmurs in the
                    # action has no independently cast performer. Do not borrow
                    # a look restricted to another event or erase its action.
                    names=_person_names(by_id[p['person_ref']])
                    def concerns(b):
                        text=b.get('speaker') if b.get('kind')=='dialogue' else b.get('text')
                        return any(n in (text or '').casefold() for n in names if len(n)>=2)
                    local=[blocks[eid][i] for i in scene.get('source_paragraph_ids',()) if i in blocks.get(eid,{})]
                    marked=[b for b in local if b.get('kind') in ('dialogue','action','narration') and concerns(b)]
                    explicit=bool(marked) and not any(b.get('kind')=='dialogue' for b in local if
                        re.search(r'众人|群体|人群|大家|crowd|guests',b.get('speaker') or '',re.I)) and all(
                        b.get('kind')=='action' and not b.get('uncertain') and
                        re.search(r'围观|路过|围了上来|围拢|窃窃私语|低声[议交]|指指点点|onlookers|passersby',b['text'],re.I) and
                        not re.search(r'为首|其中一|冲上|拉住|拦住|上前|伸手|推开|抢|抓|抱|齐声|异口同声',b['text'])
                        for b in marked)
                if (p.get('presence_type')=='visible' and p.get('look_refs')==[]
                        and d.get('crowd_reference') is True and isinstance(scope,list) and scope
                        and eid not in scope and explicit):
                    audit.append({'code':'temporary_background_not_bound','episode_id':eid,'scene_id':scene.get('scene_id'),
                                  'original_person_ref':p.get('person_ref'),'source_description':rule})
                else:kept.append(p)
            scene['people']=kept
    return audit
