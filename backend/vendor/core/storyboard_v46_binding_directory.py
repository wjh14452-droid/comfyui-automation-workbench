"""Pure legal person/LOOK directory; ownership is not episode availability.

Only existing machine assignments restrict availability. No prose, plot,
wardrobe event inference, new asset, or null escape from an owned LOOK.
"""
from copy import deepcopy
import hashlib
import json
import re

POLICY='OWNED_AND_EPISODE_ELIGIBLE_BINDING_DIRECTORY_V1'


def digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()


def _definition(asset):
    value=asset.get('definition') or {}
    if isinstance(value,str):value=json.loads(value)
    return value if isinstance(value,dict) else {}


def _eligibility(asset,episode_id):
    if asset.get('definition_status','LOCKED')!='LOCKED':return False,'not_locked'
    from wardrobe_context import unassigned_design
    if unassigned_design(asset):return False,'explicit_unassigned_design'
    usage=_definition(asset).get('usage_rules') or {}
    if not isinstance(usage,dict):return True,'no_explicit_episode_scope'
    episodes=usage.get('episode_ids')
    if not isinstance(episodes,list) or not episodes or any(not isinstance(x,str) or not x for x in episodes):
        return True,'no_explicit_episode_scope'
    if episode_id in episodes:return True,'explicit_episode_assignment'
    claim=usage.get('source_continuity_claim')
    if isinstance(claim,dict) and claim.get('policy')=='APPROVED_SOURCE_CONTINUITY_V1':
        additional=claim.get('additional_episode_ids')
        reported=claim.get('reported_episode_ids')
        if (re.fullmatch('[0-9a-f]{64}',str(usage.get('asset_quantity_snapshot_sha256') or ''))
                and usage.get('planned_look_slot') is not None
                and claim.get('asset_quantity_snapshot_sha256')==usage.get('asset_quantity_snapshot_sha256')
                and claim.get('planned_look_slot')==usage.get('planned_look_slot')
                and isinstance(additional,list) and all(isinstance(x,str) and x for x in additional)
                and isinstance(reported,list) and all(isinstance(x,str) and x for x in reported)
                and set(reported)==set(episodes)|set(additional) and episode_id in additional):
            return True,'approved_source_continuity_assignment'
    return False,'explicit_other_episode_assignment'


def _ownership(people,assets):
    """Index ownership independently of per-episode status and eligibility.

    The caller supplies its full locked registry. Fixed-group member refs retain
    their one declared group LOOK; ordinary persons own every actual child LOOK.
    """
    people=list(people.values()) if isinstance(people,dict) else list(people)
    assets=list(assets.values()) if isinstance(assets,dict) else list(assets)
    by_asset={row['asset_id']:row for row in assets}
    from group_vehicle_asset_policy import looks_by_character
    owned = looks_by_character(assets, (p['character_id'] for p in people))
    rows=[]
    for person in sorted(people,key=lambda row:row['person_ref']):
        ref=person['person_ref'];owner=person['character_id']
        actual=owned[owner]
        if ref!=owner:
            allowed=set(person.get('allowed_look_refs') or [])
            actual=[row for row in actual if row['asset_id'] in allowed]
            if not actual:raise ValueError('Fixed group member has no actual owned group LOOK')
        if owner not in by_asset or by_asset[owner].get('asset_type')!='CHARACTER':
            raise ValueError('Binding person lost its actual CHARACTER owner')
        for look in sorted(actual,key=lambda row:row['asset_id']) if actual else [None]:
            look_ref=look['asset_id'] if look else None
            rows.append({'binding_ref':'BIND_'+digest([ref,look_ref])[:24],
                'person_ref':ref,'character_id':owner,'name':person['name'],'look_ref':look_ref})
    return rows


def build(people,assets,episode_id,*,ownership=None):
    people=list(people.values()) if isinstance(people,dict) else list(people)
    assets=list(assets.values()) if isinstance(assets,dict) else list(assets)
    pairs=_ownership(people,assets) if ownership is None else ownership
    by_id={a['asset_id']:a for a in assets}
    owned={p['person_ref']:[] for p in people}
    allowed={ref:[] for ref in owned}
    rows=[];eligible=[]
    for pair in pairs:
        ref=pair['person_ref'];look=pair['look_ref']
        ok,basis=_eligibility(by_id[look],episode_id) if look is not None else (True,'no_owned_LOOK')
        row={**pair,'eligible':ok,'eligibility_basis':basis}
        rows.append(row)
        if look is not None:owned[ref].append(look)
        if ok:
            eligible.append(deepcopy(row))
            allowed[ref].append(row['binding_ref'])
    result={'policy':POLICY,'episode_id':episode_id,'owned_bindings':rows,'eligible_bindings':eligible,
            'owned_look_refs':owned,'eligible_binding_refs':allowed}
    result['directory_sha256']=digest(result)
    result['by_ref']={row['binding_ref']:deepcopy(row) for row in rows}
    return result
