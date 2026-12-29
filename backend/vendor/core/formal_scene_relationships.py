"""Opt-in formal-script relationships. Only version, field and ID linkage checks.

Scene/wardrobe/return choices are model-authored data. This module does not
infer an action, judge timing, rewrite a voice line or alter existing jobs.
"""
try:
    from backend.snapshot_copy import copy_data
except ModuleNotFoundError:  # Standalone use of the copied core.
    from copy import deepcopy as copy_data
import hashlib,json
from functools import lru_cache

@lru_cache(maxsize=128)
def _paragraph_ids(draft):
    return tuple(b['id'] for b in json.loads(draft)['blocks'])

POLICY='FORMAL_CONFIRMED_SCENE_RELATIONSHIPS_V1'
KEY='formal_scene_relationships'
RULES="""FORMAL CONFIRMED RELATIONSHIP INPUT V1. The supplied relationship table is version-bound input data from the confirmed production draft. Use its scene/time-layer/return relationships, actor positions and eligible LOOK choices while retaining the complete original actions and ordered speech. A person's exit does not move the entire camera scene. A parallel location belongs only to the actor shown there. Scene rows are not compulsory shot or ten-second boundaries. References select identities and existing looks; do not create a new costume change, restate locked clothing, add a source event or speak relationship metadata. Preserve every prior directing, dialogue, no-music, image-limit and output-schema requirement. Return only the existing complete episode JSON; no extra relationship-table output fields or review verdicts."""
PLAN_RULES="""In this existing source/asset planning pass also author a version-bound scene relationship table from all confirmed episodes. For each contiguous source span give its scene_id and source_end_id according to the caller's transport protocol, existing or planned location identity, present/flashback/dream layer, explicit return target, actually present people (including silent people and bodies), each person's planned existing look/slot choices and source evidence. Keep parallel actor locations separate from a whole-scene transition. Cover recurring identities in every relevant episode and at least one applicable look for each required visible person. Derive episode requirements and definition usage from this same table; do not independently guess them twice. Unknown age/appearance-stage decisions remain explicitly unresolved for that episode. Preserve user outfit counts, spare slots, locked identities, source dialogue, and scene changes. Do not activate every outfit in every episode. This table is input planning, not a local plot/performance audit."""
def digest(value):return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
def confirmed_source(row):
    actual=hashlib.sha256(row['draft'].encode()).hexdigest()
    if row['locked_version']!=actual:raise ValueError('Confirmed source version mismatch')
    return {'locked_version':row['locked_version'],'draft_sha256':actual}

def freeze(rows,assets,episodes,author):
    sources={r['episode_id']:confirmed_source(r) for r in rows}
    table={'policy':POLICY,'author':author,'sources':sources,'asset_base_sha256':digest(assets),'episodes':copy_data(episodes)}
    validate(table,rows,assets);table['snapshot_sha256']=digest(table);return table
def validate(table,rows,assets):
    if table.get('policy')!=POLICY:raise ValueError('Unsupported relationship version')
    if 'snapshot_sha256'in table and table['snapshot_sha256']!=digest({k:v for k,v in table.items()if k!='snapshot_sha256'}):raise ValueError('Relationship snapshot changed')
    by_asset={a['asset_id']:a for a in assets};by_ep={r['episode_id']:r for r in rows}
    if set(table['episodes'])!=set(by_ep):raise ValueError('Relationship episode set differs from confirmed source')
    for ep,entry in table['episodes'].items():
        r=by_ep[ep]
        if table['sources'][ep]['locked_version']!=r['locked_version']:raise ValueError('Relationship confirmed source changed')
        validate_episode(entry,r,by_asset)
    return True

def validate_episode(entry,row,by_asset):
    ids=_paragraph_ids(row['draft']);covered=[];seen=set()
    for scene in entry['scenes']:
        if scene['scene_id']in seen:raise ValueError('Duplicate scene identity')
        seen.add(scene['scene_id']);covered.extend(scene['source_paragraph_ids'])
        if not scene['location_refs']or any(by_asset.get(x,{}).get('asset_type')!='LOCATION'for x in scene['location_refs']):raise ValueError('Scene LOCATION missing')
        if any(x not in ids for x in scene['source_evidence_ids']):raise ValueError('Scene source anchor missing')
        for p in scene['people']:
            if by_asset.get(p['person_ref'],{}).get('asset_type')!='CHARACTER':raise ValueError('Scene CHARACTER missing')
            if not p['look_refs']:raise ValueError('Required visible person has no look')
            for look in p['look_refs']:
                a=by_asset.get(look,{})
                from group_vehicle_asset_policy import look_allows_person
                if not look_allows_person(a,p['person_ref']):raise ValueError('Person LOOK ownership mismatch')
            if any(loc not in scene['location_refs']for loc in p['location_refs']):raise ValueError('Actor location outside declared scene locations')
    if tuple(covered)!=ids:raise ValueError('Relationship spans do not preserve exact confirmed paragraph order/coverage')
    if any(s.get('return_to')and s['return_to']not in seen for s in entry['scenes']):raise ValueError('Unknown scene return reference')

def corrected_catalog(assets,table):
    result=copy_data(assets);uses={}
    for ep,e in table['episodes'].items():
        for s in e['scenes']:
            for p in s['people']:
                for look in p['look_refs']:uses.setdefault(look,set()).add(ep)
    changes=[]
    for a in result:
        if a['asset_id']not in uses:continue
        definition=json.loads(a['definition'])if isinstance(a['definition'],str)else copy_data(a['definition']);usage=definition.setdefault('usage_rules',{});prior=list(usage.get('episode_ids')or[])
        if not prior:continue
        additional=sorted(uses[a['asset_id']]-set(prior))
        if not additional:continue
        usage['episode_ids']=sorted(set(prior)|set(additional))
        phase=definition.get('phase_usage','')
        note='正式场次关系表补充沿用：'+','.join(additional)
        definition['phase_usage']=phase+[note] if isinstance(phase,list) else str(phase)+'；'+note
        changes.append({'asset_id':a['asset_id'],'before_episode_ids':prior,'after_episode_ids':usage['episode_ids'],'additional_episode_ids':additional,'relationship_snapshot_sha256':table['snapshot_sha256']})
        a['definition']=json.dumps(definition,ensure_ascii=False,separators=(',',':'))if isinstance(a['definition'],str)else definition
    return result,changes
def prepare_context(template,rows,assets,table,episode_id):
    validate(table,rows,assets)
    if table['episodes'][episode_id].get('unresolved'):raise ValueError('Relationship episode has unresolved input decisions')
    row=next(r for r in rows if r['episode_id']==episode_id)
    catalog,changes=corrected_catalog(assets,table)
    return episode_context(template,row,catalog,table),changes

def episode_context(template,row,catalog,table):
    """Project a previously checked relationship table. The caller owns catalog."""
    episode_id=row['episode_id']
    entry=table['episodes'][episode_id]
    if entry.get('unresolved'):raise ValueError('Relationship episode has unresolved input decisions')
    draft=json.loads(row['draft'])
    remove={'episode_id','production_script','global_asset_registry','source_cursor','previous_end_state','previous_accepted_scene','previous_planned_reference_scene','scene_location_bindings','scene_location_approved_images','planned_reference_diagnostics','planned_reference_provenance','storyboard_planned_reference_sha256','storyboard_scene_image_snapshot','storyboard_content_review_policy','_scene_anchor_blocks','_planned_reference_location_pins'}
    c={k:copy_data(v)for k,v in template.items()if k not in remove and not k.startswith('_')}
    from storyboard_scene_continuity_v2 import POLICY as scene_policy,pending_image
    blocks={b['id']:copy_data(b)for b in draft['blocks']};anchors=[];mapping={};pins={}
    for s in entry['scenes']:
        mapping[s['scene_id']]=list(s['location_refs']);pins[s['scene_id']]=pending_image(s['location_refs'][0],0)
        for pid in s['source_paragraph_ids']:
            b=blocks[pid];b['_scene_location_instance_key']=s['scene_id'];b['_logical_scene_context_key']=s['place'];anchors.append(b)
    c.update(episode_id=episode_id,production_script=draft,global_asset_registry=catalog,source_cursor=0,previous_end_state={},previous_accepted_scene={},previous_planned_reference_scene={},storyboard_scene_continuity_policy=scene_policy,storyboard_scene_location_contract=1,scene_location_bindings=mapping,scene_location_approved_images=pins,_scene_anchor_blocks=anchors)
    c[KEY]={'policy':POLICY,'snapshot_sha256':table['snapshot_sha256'],'confirmed_source_sha256':row['locked_version'],'confirmed_structure_sha256':digest(draft),'episode':copy_data(entry)}
    c['_verified_cast_visual_scope']=copy_data(template.get('_verified_cast_visual_scope',{}))
    return c
def attach(system,payload,context):
    relation=context.get(KEY)
    if relation is None:return system,payload
    if relation.get('policy')!=POLICY or relation.get('confirmed_structure_sha256')!=digest(context['production_script']):raise ValueError('Relationship request policy/source mismatch')
    payload=copy_data(payload);payload[KEY]=copy_data(relation)
    return system+'\n\n'+RULES,payload
def planning_request(rows,assets):
    return PLAN_RULES,{'confirmed_sources':[{'episode_id':r['episode_id'],'locked_version':r['locked_version'],'draft':json.loads(r['draft'])}for r in rows],'locked_catalog':copy_data(assets),'relationship_policy':POLICY}

def resolve_scene_binding(candidates,snapshot,context,shot,visual_ids):
    """Resolve declared adjacent source spans; no shot/action/timing edits.

    The relationship table states that its boundaries are not mandatory cuts.
    Require the declared boundary paragraph, IDs from only its two adjacent
    spans, and a unique side that actually owns the API-chosen LOCATION.
    """
    if len(candidates)==1:return candidates[0]
    relation=context.get(KEY)
    if relation is None:raise ValueError('Chosen scene has no unique frozen source binding')
    matches=[];scenes=relation['episode']['scenes'];location=shot['scene_ref']
    for left,right in zip(scenes,scenes[1:]):
        a=set(left['source_paragraph_ids']);b=set(right['source_paragraph_ids'])
        if (not visual_ids&a or not visual_ids&b or not visual_ids<=a|b
                or right['source_paragraph_ids'][0] not in visual_ids):continue
        sides=[row for row in (left,right)if location in row['location_refs']]
        if len(sides)!=1:continue
        matches.extend(row for row in snapshot['scenes'][location]if row['scene_instance_key']==sides[0]['scene_id'])
    if len(matches)!=1:raise ValueError('Chosen scene has no unique frozen source binding')
    return matches[0]
