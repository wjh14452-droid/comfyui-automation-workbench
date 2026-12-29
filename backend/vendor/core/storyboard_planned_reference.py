"""Frozen source-reference planning, never a previous storyboard acceptance.

Only new REFERENCE_SCOPE_ONLY_V1 jobs opt in. Plans are copy-only projections
of the complete locked source/catalog and contain no generated dialogue, action
verdict, provider call, task writer or synthetic native receipt.
"""
from copy import deepcopy
import hashlib
import json
import time

BODY = 'storyboard_planned_reference_snapshot'
HASH = 'storyboard_planned_reference_sha256'
POLICY = 'LOCKED_SOURCE_PLANNED_REFERENCES_V1'
SCHEMA = 2
_VIEW_RECEIPT = 'storyboard_source_projection_derivation'


def digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,
        separators=(',', ':'),allow_nan=False).encode('utf8')).hexdigest()


def _review(value):
    from storyboard_reference_scope_policy import marker
    return marker(value)


def frozen_markers(inputs):
    marked = _review(inputs)
    if HASH not in inputs:
        return {}
    value = inputs[HASH]
    if (not marked or not isinstance(value,str) or len(value)!=64
            or any(c not in '0123456789abcdef' for c in value)):
        raise ValueError('PLANNED_REFERENCE_FROZEN_HASH_INVALID')
    return {HASH:value}


def uses_plan(inputs):
    if not _review(inputs):
        if BODY in inputs or HASH in inputs:
            raise ValueError('PLANNED_REFERENCE_LEGACY_INPUT_CANNOT_GAIN_PLAN')
        return False
    if (not isinstance(inputs.get(BODY),dict) or inputs[BODY].get('schema_version')!=SCHEMA
            or frozen_markers(inputs).get(HASH)!=digest(inputs[BODY])):
        raise ValueError('PLANNED_REFERENCE_FROZEN_BODY_CHANGED')
    return True


def _source_view(row, project, inputs):
    from storyboard_source_type_projection import derive_for_new_job
    script = json.loads(row['draft'])
    if hashlib.sha256(row['draft'].encode('utf8')).hexdigest()!=row['locked_version']:
        raise ValueError('PLANNED_REFERENCE_LOCKED_SOURCE_CHANGED')
    # Request provenance differs by real job ID. The source structure itself
    # must be identical; a planning-only dictionary is never stored as a job.
    projection_job = {'job_id':'SOURCE_REFERENCE_PLANNING_ONLY', 'project_id':project,
        'job_type':'STORYBOARD_EPISODE','target_id':row['episode_id'],
        'payload':inputs,'versions':inputs}
    view = derive_for_new_job(script,projection_job)
    return {k:v for k,v in view.items() if k!=_VIEW_RECEIPT}


def _reference_assets(assets):
    """Ambiguous model LOC evidence goes to the existing generation response.

    Never rewrite the catalog. An ambiguous source ref is removed only from
    this local projection copy, so it cannot replace an inherited pinned LOC.
    Explicit source movement still clears that inherited place normally.
    """
    values=deepcopy(assets);by_ref={};references=[]
    for row in values:
        if row.get('asset_type')!='LOCATION':
            continue
        refs=row.get('evidence') or []
        if isinstance(refs,str):refs=json.loads(refs)
        definition=row.get('definition') or {}
        if isinstance(definition,str):definition=json.loads(definition)
        if not refs and isinstance(definition,dict):refs=definition.get('evidence',[])
        refs=refs if isinstance(refs,list) else []
        references.append((row,definition,refs))
        for ref in refs:
            if isinstance(ref,str):by_ref.setdefault(ref,set()).add(row['asset_id'])
    ambiguous={ref:sorted(ids) for ref,ids in by_ref.items() if len(ids)>1}
    for row,definition,refs in references:
        kept=[ref for ref in refs if not isinstance(ref,str) or ref not in ambiguous]
        row['evidence']=kept
        if isinstance(definition,dict):row['definition']={**definition,'evidence':kept}
    return values,ambiguous


def _project(row, view, assets, images, previous, epoch):
    from storyboard_scene_continuity_v2 import project, POLICY as scene_policy
    mapping,blocks,pins=project(view['blocks'],row['episode_id'],assets,images,
                               previous,epoch,policy=scene_policy)
    projected=[]
    for block in blocks:
        projected.append({k:deepcopy(block[k]) for k in ('id','_scene_location_instance_key',
            '_logical_scene_context_key','_same_place_location_evidence_conflict') if k in block})
    final=next((b for b in reversed(blocks) if b.get('analysis_only') is not True),{})
    sid=final.get('_scene_location_instance_key')
    ids=mapping.get(sid,[])
    terminal={'location_asset_id':ids[0] if ids else None,
        'approved_image':deepcopy(pins.get(sid)) if ids else None,
        'scene_context_key':final.get('_logical_scene_context_key','')}
    return {'scene_location_bindings':mapping,'scene_location_approved_images':pins,
            'blocks':projected,'source_structure_sha256':digest(view),
            'entry':deepcopy(previous),'exit':terminal}


def _scope_fingerprints(rows,assets,registry,project,production,inputs):
    """Hash immutable source strings without parsing or projecting their drafts."""
    from storyboard_scene_continuity_v2 import SNAPSHOT
    if (not rows or any(row.get('project_id')!=project or row.get('status')!='LOCKED' for row in rows)
            or digest([(r['episode_id'],r['locked_version']) for r in rows])!=production
            or registry.get('status')!='LOCKED'):
        raise ValueError('PLANNED_REFERENCE_TECHNICAL_INPUT_VERSION_CHANGED')
    row_facts=[]
    for row in rows:
        raw=row.get('draft')
        if not isinstance(raw,str) or hashlib.sha256(raw.encode('utf8')).hexdigest()!=row['locked_version']:
            raise ValueError('PLANNED_REFERENCE_LOCKED_SOURCE_CHANGED')
        row_facts.append({k:({'utf8_sha256':hashlib.sha256(v.encode('utf8')).hexdigest()}
                            if isinstance(v,str) else v) for k,v in row.items()})
    return {'source_bindings':[{k:r[k] for k in ('episode_id','episode_order','locked_version')} for r in rows],
        'raw_source_rows_sha256':digest(row_facts),
        'asset_rows_sha256':digest(assets),'asset_registry_sha256':digest(registry),
        'approved_image_snapshot_sha256':digest(inputs[SNAPSHOT]),
        'projection_inputs_sha256':digest({k:v for k,v in inputs.items() if k not in (BODY,HASH)})}


def _validate_plan_scope(body,rows,assets,registry,project,production,skill_id,skill_version,inputs):
    if (body.get('schema_version')!=SCHEMA or body.get('policy')!=POLICY
            or body.get('project_id')!=project or body.get('production_version')!=production
            or body.get('skill_id')!=skill_id or body.get('skill_version')!=skill_version
            or type(body.get('approval_epoch')) not in (float,int) or body['approval_epoch']<0):
        raise ValueError('PLANNED_REFERENCE_SCOPE_PLAN_CHANGED')
    fingerprints=_scope_fingerprints(rows,assets,registry,project,production,inputs)
    if any(body.get(key)!=value for key,value in fingerprints.items()):
        raise ValueError('PLANNED_REFERENCE_SCOPE_PLAN_CHANGED')


def build_plan(rows, assets, registry, project, production, skill_id, skill_version, inputs, epoch):
    """Birth-only complete-source projection; never called by entry readers."""
    from storyboard_scene_continuity_v2 import SNAPSHOT
    fingerprints=_scope_fingerprints(rows,assets,registry,project,production,inputs)
    if type(epoch) not in (float,int) or epoch<0:
        raise ValueError('PLANNED_REFERENCE_APPROVAL_EPOCH_INVALID')
    safe_assets,ambiguous=_reference_assets(assets)
    from storyboard_scene_continuity_v2 import approved_image_index,pending_image
    location_pins=approved_image_index(inputs[SNAPSHOT])
    for asset in assets:
        aid=asset.get('asset_id')
        if asset.get('asset_type')=='LOCATION' and isinstance(aid,str) and aid.startswith('LOC_') and aid not in location_pins:
            location_pins[aid]=pending_image(aid,epoch)
    previous={};episodes=[]
    for row in rows:
        view=_source_view(row,project,inputs)
        projection=_project(row,view,safe_assets,inputs[SNAPSHOT],previous,epoch)
        episodes.append({'episode_id':row['episode_id'],'locked_version':row['locked_version'],**projection})
        previous=deepcopy(projection['exit'])
    return {'schema_version':SCHEMA,'policy':POLICY,'project_id':project,'production_version':production,
        'skill_id':skill_id,'skill_version':skill_version,'approval_epoch':epoch,
        **fingerprints,
        'location_image_pins':location_pins,
        'episodes':episodes,'model_location_evidence_ambiguities':ambiguous,
        'authority':'SOURCE_REFERENCE_PLAN_ONLY_NOT_NATIVE_ACCEPTANCE',
        'semantic_verdict':'NOT_GRANTED','provider_calls':0}


def reference_context(context,segment=None):
    """An API may choose an existing LOC only where source planning is unbound.

    Known plan bindings never change. Same-episode saved logical reference is
    retained, but no whole preceding episode completion is required.
    """
    if not _review(context):return context
    provenance=context.get('planned_reference_provenance') or {}
    if (provenance.get('snapshot_sha256')!=context.get(HASH)
            or provenance.get('authority')!='SOURCE_REFERENCE_PLAN_ONLY_NOT_NATIVE_ACCEPTANCE'):
        raise ValueError('PLANNED_REFERENCE_REQUEST_PROVENANCE_REQUIRED')
    available=context.get('_planned_reference_location_pins')
    if not isinstance(available,dict):raise ValueError('PLANNED_REFERENCE_LOCATION_PINS_MISSING')
    mappings=deepcopy(context.get('scene_location_bindings',{}))
    pins=deepcopy(context.get('scene_location_approved_images',{}))
    scenes={b.get('_scene_location_instance_key') for b in context.get('_scene_anchor_blocks',[]) if b.get('analysis_only') is not True}
    previous=context.get('previous_end_state') or {}
    logical=previous.get('_logical_scene') if isinstance(previous,dict) else None
    prior_scene=previous.get('scene_instance_key') if isinstance(previous,dict) else None
    if isinstance(logical,dict) and prior_scene in scenes and not mappings.get(prior_scene) and logical.get('location_asset_id'):
        aid=logical['location_asset_id']
        if logical.get('approved_image')!=available.get(aid):raise ValueError('PLANNED_REFERENCE_SAME_EPISODE_PIN_CHANGED')
        mappings[prior_scene]=[aid];pins[prior_scene]=deepcopy(available[aid])
    choices={}
    if isinstance(segment,dict):
        for shot in segment.get('shots',[]) if isinstance(segment.get('shots'),list) else []:
            if not isinstance(shot,dict):continue
            sid=shot.get('scene_instance_key')
            if sid not in scenes or mappings.get(sid):continue
            for aid in shot.get('visible_asset_ids',[]) if isinstance(shot.get('visible_asset_ids'),list) else []:
                if isinstance(aid,str) and aid.startswith('LOC_'):choices.setdefault(sid,set()).add(aid)
        for sid,ids in choices.items():
            if len(ids)==1 and next(iter(ids)) in available:
                aid=next(iter(ids));mappings[sid]=[aid];pins[sid]=deepcopy(available[aid])
    return {**context,'scene_location_bindings':mappings,'scene_location_approved_images':pins}
