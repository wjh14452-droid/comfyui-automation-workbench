"""Pure R42 reference projection from one API person/scene/prop fact set.
No I/O, model call, scene/LOOK invention, action planning or provider authority.
"""
from copy import deepcopy
import hashlib,json

from group_vehicle_asset_policy import look_allows_person
POLICY='LOCKED_PAIR_SCENE_PROP_UNION_V1'
KEY='reference_mapping'
def digest(v):return hashlib.sha256(json.dumps(v,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()
def reject(code,path,message):
    e=ValueError(message);e.code=code;e.diagnostics=[{'code':code,'path':path,'message':message}];raise e
def definition(a):
    d=a.get('definition')or{};return json.loads(d)if isinstance(d,str)else d

def pair(snapshot,person_ref,look_ref,path):
    person=snapshot['people'].get(person_ref)
    if person is None:reject('R42_REFERENCE_IDENTITY_MISMATCH',path,'Unknown locked person identity')
    allowed=person['allowed_look_refs']
    if look_ref is None:
        if allowed:reject('R42_REFERENCE_IDENTITY_MISMATCH',path,'Visible person must choose its locked LOOK rather than the CHARACTER face identity')
        aid=person['character_id']
    elif look_ref not in allowed or not look_allows_person(snapshot['assets'].get(look_ref,{}),person['character_id']):
        reject('R42_REFERENCE_IDENTITY_MISMATCH',path,'Selected LOOK is neither owned by this exact locked person nor explicitly shared with them')
    else:aid=look_ref
    if aid not in snapshot['assets']:reject('R42_REFERENCE_IDENTITY_MISMATCH',path,'Locked visual reference is absent')
    return person,aid

def expand(raw,snapshot,context,*,turn_projection=None,required_images_by_segment=None,
           describe_locked_look=None, excluded_images_by_segment=None):
    """Return legacy internal structure plus a raw-bound deterministic map.
    Input has already passed the exact R42 Schema. Extra unused descriptions
    remain in raw; only actual text fallback needs a legacy text-master row.
    """
    output,maps=project(raw,snapshot,turn_projection=turn_projection,
        required_images_by_segment=required_images_by_segment,describe_locked_look=describe_locked_look,
        excluded_images_by_segment=excluded_images_by_segment)
    return output,{'policy':POLICY,'input_sha256':digest(raw),'snapshot_sha256':digest(snapshot),'segments':maps,'derived_raw_sha256':digest(output)}


def project(raw,snapshot,*,turn_projection=None,required_images_by_segment=None,
            describe_locked_look=None,excluded_images_by_segment=None):
    """Project the same verified references without signing a discarded render map."""
    assets=snapshot['assets'];limit=snapshot['wire']['image_reference_limit']
    descriptions={};locked={}
    for r in snapshot['locked'].values():locked[(r['person_ref'],r['look_ref'])]=deepcopy(r)
    keys={(r['person_ref'],r['look_ref']):r for r in snapshot['text_keys'].values()}
    for i,r in enumerate(raw['appearance_candidates']):
        k=(r['person_ref'],r['look_ref']);pair(snapshot,*k,'appearance_candidates['+str(i)+']')
        if k in descriptions:reject('R42_TEXT_DESCRIPTION_DUPLICATE','appearance_candidates','One person/LOOK must have one description')
        if k in locked:reject('R42_TEXT_DESCRIPTION_REWRITE','appearance_candidates','Existing locked text description must not be rewritten')
        if not isinstance(r['text_description'],str)or not r['text_description'].strip():reject('R42_TEXT_DESCRIPTION_MISSING','appearance_candidates','Nonempty unique text description required')
        descriptions[k]=r['text_description']
    output=deepcopy(raw);output.pop('appearance_candidates');output['text_only_people']=[]
    emitted=set();maps=[]
    for index,item in enumerate(output['segments']):
        seg=item['segment'];all_ids=[];mandatory=set();per_shot=[];pairs={}
        excluded=(excluded_images_by_segment or {}).get(index,set())
        legacy_ranks={};continuity_ranks={}
        continuity_order = False
        speaker_ids={snapshot['speakers'][l['speaker_ref']]['character_id']for sh in seg['shots']for l in sh['dialogue']}
        for si,sh in enumerate(seg['shots']):
            candidates=[];seen_people=set()
            deliveries = turn_projection['segments'][index]['shots'][si]['lines'] if turn_projection is not None else []
            visual_only = {line['line_index'] for line in deliveries if line['delivery'] == 'visual_only'}
            speaking_refs = {line['speaker_ref'] for li,line in enumerate(sh['dialogue'])
                             if line.get('voice_mode', 'spoken') == 'spoken' and li not in visual_only}
            for pi,p in enumerate(sh['visible_characters']):
                k=(p['person_ref'],p['look_ref']);identity,aid=pair(snapshot,*k,'segments['+str(index)+'].shots['+str(si)+'].visible_characters['+str(pi)+']')
                if p['person_ref']in seen_people:reject('R42_REFERENCE_IDENTITY_DUPLICATE','visible_characters','A shot repeats one person identity, including conflicting LOOK selections')
                seen_people.add(p['person_ref']);pairs[k]=(identity,aid)
                if aid not in candidates:candidates.append(aid)
                person = assets[identity['character_id']]
                person_definition = definition(person)
                lead = person_definition.get('role_tier', person.get('role_tier')) == 'LEAD'
                continuous = not lead and person_definition.get('continuity_image_required') is True
                if lead:mandatory.add(aid)
                legacy_rank = 0 if lead else 1 if identity['character_id'] in speaker_ids else 3
                rank = 0 if lead else 1 if p['person_ref'] in speaking_refs else 2 if continuous else 3
                continuity_order = continuity_order or continuous
                legacy_ranks[aid]=min(legacy_rank,legacy_ranks.get(aid,legacy_rank))
                continuity_ranks[aid]=min(rank,continuity_ranks.get(aid,rank))
            scene_ref=sh['scene_ref']
            if scene_ref not in snapshot['scenes']:reject('R42_REFERENCE_IDENTITY_MISMATCH','scene_ref','Unknown frozen logical scene')
            if sh['scene_image_required']:
                if assets.get(scene_ref,{}).get('asset_type')!='LOCATION':reject('R42_SCENE_IMAGE_UNAVAILABLE','scene_ref','Logical scene has no selected actual locked LOCATION image')
                if scene_ref not in candidates:candidates.append(scene_ref)
                mandatory.add(scene_ref)
            for aid in sh['prop_refs']:
                if assets.get(aid,{}).get('asset_type')!='PROP':reject('R42_REFERENCE_IDENTITY_MISMATCH','prop_refs','Unknown or non-PROP image identity')
                if aid not in candidates:candidates.append(aid)
                mandatory.add(aid)
            for aid in candidates:
                if aid not in all_ids:all_ids.append(aid)
            per_shot.append(candidates)
        if required_images_by_segment is not None:
            required = required_images_by_segment.get(index, set())
            if not required.issubset(all_ids):
                reject('R42_REFERENCE_IDENTITY_MISMATCH','shots','Required images are absent from the locked candidates')
            mandatory.update(required)
        if excluded:
            mandatory.difference_update(excluded)
        if len(mandatory)>limit:
            if required_images_by_segment is not None:
                reject('R42_REQUIRED_REFERENCE_CAPACITY', 'shots', f'本段有 {len(mandatory)} 张必需参考图，超过 {limit} 张上限。请拆分分镜段，保留原对白和动作。')
            reject('R42_REFERENCE_CAPACITY','shots','Protected lead/location/prop images exceed the actual interface limit')
        eligible=[aid for aid in all_ids if aid not in excluded]
        selected=set(eligible)
        if len(eligible)>limit:
            selected=set(mandatory)
            # Existing segments without the new catalog marker retain their frozen image choice.
            ranks=continuity_ranks if continuity_order else legacy_ranks
            ranked=sorted((aid for aid in eligible if aid not in mandatory),key=lambda aid:(ranks.get(aid,2),all_ids.index(aid)))
            selected.update(ranked[:limit-len(selected)])
        union=[aid for aid in all_ids if aid in selected]
        if not 1<=len(union)<=limit:reject('R42_REFERENCE_CAPACITY','shots','Actual reference union must fit the unchanged 1..limit image interface')
        refs=[]
        for si,sh in enumerate(seg['shots']):
            sh['visible_asset_ids']=[aid for aid in per_shot[si]if aid in selected];sh.pop('prop_refs')
            for p in sh['visible_characters']:
                k=(p['person_ref'],p['look_ref']);identity,aid=pairs[k]
                if aid in selected:p.update(reference_mode='image',text_ref=None)
                else:
                    if k not in keys:reject('R42_TEXT_DESCRIPTION_MISSING','appearance_candidates','Omitted visible person has no issued locked person/LOOK text identity')
                    key=keys[k]['text_ref'];desc=locked.get(k,{}).get('text_description',descriptions.get(k))
                    if not desc and describe_locked_look is not None:
                        desc = describe_locked_look(assets[identity['character_id']], assets[aid])
                    if not desc:reject('R42_TEXT_DESCRIPTION_MISSING','appearance_candidates','A genuinely omitted visible person needs its one API or locked description')
                    p.update(reference_mode='text_only',text_ref=key)
                    if key not in refs:refs.append(key)
                    if k not in locked and key not in emitted:
                        output['text_only_people'].append({'text_ref':key,'text_description':desc});emitted.add(key)
            # The single raw person/scene/prop facts above remain unchanged.
        seg['text_only_person_refs']=refs
        maps.append({'policy':POLICY,'segment_index':index,'candidate_image_union':all_ids,'selected_image_union':union,
            'text_only_person_refs':refs,'image_limit':limit,'selection':(
                'all_images' if len(all_ids)<=limit else
                'required_shot_images_first' if required_images_by_segment is not None else
                'protected_then_current_speaker_then_continuity_then_source_order' if continuity_order
                else 'protected_then_current_speaker_then_source_order')})
    return output,maps
