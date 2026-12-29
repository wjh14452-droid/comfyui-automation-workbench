"""Bind evidence-matched locked scene assets into storyboard shots."""
from __future__ import annotations

import json
from typing import Any


def _as_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return [value] if value.strip() else []
        return parsed if isinstance(parsed, list) else []
    return []


def scene_location_projection(script: dict[str, Any], episode_id: str,
                            assets: list[dict[str, Any]]):
    """Project evidence-backed location boundaries and map them to LOCATION IDs."""
    blocks = script.get('blocks') if isinstance(script, dict) else None
    if not isinstance(blocks, list) or not episode_id or not isinstance(assets, list):
        return {}, []
    from v2_scene_anchor import source_scene_ids

    location_ids_by_paragraph: dict[str, list[str]] = {}
    for asset in assets:
        if not isinstance(asset, dict) or asset.get('asset_type') != 'LOCATION':
            continue
        if asset.get('definition_status', 'LOCKED') != 'LOCKED':
            continue
        if str(asset.get('scope', 'GLOBAL')).upper() != 'GLOBAL':
            continue
        asset_id = asset.get('asset_id')
        if not isinstance(asset_id, str) or not asset_id.startswith('LOC_'):
            continue
        refs = _as_list(asset.get('evidence'))
        if not refs:
            definition = asset.get('definition')
            if isinstance(definition, str):
                try:
                    definition = json.loads(definition)
                except (TypeError, ValueError):
                    definition = None
            if isinstance(definition, dict):
                refs = _as_list(definition.get('evidence'))
        exact_refs = {ref for ref in refs if isinstance(ref, str)}
        for block in blocks:
            if not isinstance(block, dict) or not isinstance(block.get('id'), str):
                continue
            paragraph_ref = f'{episode_id}:{block["id"]}'
            if paragraph_ref in exact_refs:
                location_ids_by_paragraph.setdefault(paragraph_ref, []).append(asset_id)

    if not location_ids_by_paragraph:
        return {}, [dict(block) for block in blocks]
    scene_ids = source_scene_ids(blocks, episode_id, location_ids_by_paragraph)
    locations: dict[str, set[str]] = {}
    projected = [dict(block) for block in blocks]
    for block, scene_id in zip(projected, scene_ids):
        if not isinstance(block, dict) or not isinstance(block.get('id'), str):
            continue
        ref = f'{episode_id}:{block["id"]}'
        for asset_id in location_ids_by_paragraph.get(ref, []):
            locations.setdefault(scene_id, set()).add(asset_id)
    # Keep scene IDs in a separate projection: source hashes always use the
    # unchanged imported script, including during native replay and save.
    for block, scene_id in zip(projected, scene_ids):
        if isinstance(block, dict):
            block['_scene_location_instance_key'] = scene_id
    return ({scene_id: sorted(asset_ids)
            for scene_id, asset_ids in sorted(locations.items()) if len(asset_ids) == 1}, projected)


def scene_location_bindings(script, episode_id, assets):
    return scene_location_projection(script, episode_id, assets)[0]


def source_scene_reference_context(context, end=None):
    """Expose caller IDs with original paragraph coordinates, never rewrite source."""
    script=context.get('production_script')
    if context.get('storyboard_scene_location_contract')!=1 or not isinstance(script,dict):
        return {}
    from storyboard_cursor import fragments,blocks_of
    from storyboard_scene_continuity_v2 import marker as continuous
    if continuous(context):
        mapping=context.get('scene_location_bindings',{})
        projected=context.get('_scene_anchor_blocks',[])
    else:
        mapping,projected=scene_location_projection(script,context['episode_id'],context['global_asset_registry'])
    if not mapping and not continuous(context):return {}
    blocks=blocks_of(script)
    refs={f['paragraph_id'] for f in fragments(context.get('source_cursor',0),len(blocks) if end is None else end,blocks)}
    rows=[{'paragraph_id':b['id'],'scene_instance_key':b['_scene_location_instance_key'],
        'location_asset_ids':mapping.get(b['_scene_location_instance_key'],[]),
        **({'logical_scene_context_key':b.get('_logical_scene_context_key','')} if continuous(context) else {})} for b in projected if b['id'] in refs and (not continuous(context) or b.get('analysis_only') is not True)]
    allowed=list(dict.fromkeys(row['scene_instance_key'] for row in rows))
    return {'scene_location_bindings':mapping,'source_scene_references':rows,
        'allowed_scene_instance_keys':allowed}


def apply_scene_location_bindings(segment: dict[str, Any],
                                  bindings: dict[str, list[str]] | None) -> dict[str, Any]:
    """Ensure evidence-matched scene references appear in shots and segment bindings."""
    if not isinstance(segment, dict) or not isinstance(bindings, dict) or not bindings:
        return segment
    shots = segment.get('shots')
    if not isinstance(shots, list):
        return segment
    updated = []
    union = []
    for shot in shots:
        if not isinstance(shot, dict):
            updated.append(shot)
            continue
        value = dict(shot)
        visible = value.get('visible_asset_ids')
        if isinstance(visible, list) and all(isinstance(item, str) for item in visible):
            visible = list(visible)
            required = bindings.get(value.get('scene_instance_key'), [])
            for asset_id in required if isinstance(required, list) else []:
                if isinstance(asset_id, str) and asset_id not in visible:
                    visible.append(asset_id)
            value['visible_asset_ids'] = visible
            for asset_id in visible:
                if asset_id not in union:
                    union.append(asset_id)
        updated.append(value)
    return {**segment, 'shots': updated, 'asset_bindings': union}


def validate_scene_location_bindings(segment: dict[str, Any],
                                     bindings: dict[str, list[str]] | None) -> list[dict[str, str]]:
    """Return omissions for paths where a reviewed candidate must stay unchanged."""
    if not isinstance(bindings, dict) or not bindings:
        return []
    issues = []
    shots = segment.get('shots') if isinstance(segment, dict) else None
    if not isinstance(shots, list):
        return [{'code': 'SCENE_LOCATION_REFERENCE', 'path': 'shots',
                 'message': 'Evidence-matched scene references require shots'}]
    for index, shot in enumerate(shots):
        if not isinstance(shot, dict):
            continue
        expected = bindings.get(shot.get('scene_instance_key'), [])
        visible = shot.get('visible_asset_ids')
        visible = set(visible) if isinstance(visible, list) and all(isinstance(x, str) for x in visible) else set()
        for asset_id in expected if isinstance(expected, list) else []:
            if asset_id not in visible:
                issues.append({'code': 'SCENE_LOCATION_REFERENCE',
                               'path': f'shots[{index}].visible_asset_ids',
                               'message': f'Missing evidence-matched scene reference {asset_id}'})
    return issues


def instruction(context: dict[str, Any]) -> str:
    bindings = context.get('scene_location_bindings') if isinstance(context, dict) else None
    if not isinstance(bindings, dict) or not bindings:
        return ''
    compact = json.dumps(bindings, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return ('\nCALLER SCENE LOCATION REFERENCES: scene_location_bindings maps source-local '
            'scene_instance_key values to exact locked LOCATION asset IDs, matched from the '
            'original paragraph evidence. Every shot in a mapped scene must include all mapped '
            'IDs in visible_asset_ids; asset_bindings must include their union. Preserve these '
            'IDs during repair and audit. Do not substitute prose or a different LOC ID. '
            'Use no mapped ID in another scene. Map: ' + compact + '\n')


def continuous_scene_context(script: dict[str, Any], episode_id: str,
                             assets: list[dict[str, Any]], approved_images: list[dict[str, Any]],
                             previous_accepted_scene: dict[str, Any] | None = None, approval_epoch=0,
                             *, policy=None) -> dict[str, Any]:
    """New-job opt-in projection; old scene_location_projection stays byte-compatible."""
    from storyboard_scene_continuity_v2 import project, POLICY
    policy = POLICY if policy is None else policy
    blocks = script.get('blocks') if isinstance(script, dict) else None
    if not isinstance(blocks, list):
        raise ValueError('SCENE_SOURCE_BLOCKS_REQUIRED')
    mapping, projected, versions = project(blocks, episode_id, assets, approved_images,
                                          previous_accepted_scene, approval_epoch, policy=policy)
    return {'storyboard_scene_continuity_policy': policy,
            'scene_location_bindings': mapping, 'scene_location_approved_images': versions,
            '_scene_anchor_blocks': projected,
            'previous_accepted_scene': previous_accepted_scene or {}}


def apply_continuous_scene_bindings(segment: dict[str, Any],
                                    bindings: dict[str, list[str]]) -> dict[str, Any]:
    """Bind each visible setting; a pure person close-up may omit the LOC image."""
    if not isinstance(segment, dict) or not isinstance(segment.get('shots'), list):
        return segment
    shots = []
    for shot in segment['shots']:
        if not isinstance(shot, dict):
            shots.append(shot)
            continue
        item = dict(shot)
        required = bindings.get(item.get('scene_instance_key'), [])
        visible = item.get('visible_asset_ids')
        if isinstance(visible, list) and all(isinstance(x, str) for x in visible):
            visible = list(visible)
            if item.get('shot_scale') != 'close_up' or item.get('scene_image_required') is True:
                for aid in required:
                    if aid not in visible:
                        visible.append(aid)
            item['visible_asset_ids'] = visible
        shots.append(item)
    union = list(dict.fromkeys(aid for shot in shots if isinstance(shot, dict)
                               for aid in shot.get('visible_asset_ids', [])
                               if isinstance(aid, str)))
    return {**segment, 'shots': shots, 'asset_bindings': union}


def validate_continuous_scene_bindings(segment: dict[str, Any],
                                       bindings: dict[str, list[str]],
                                       versions: dict[str, dict[str, Any]],
                                       approved_images: list[dict[str, Any]]) -> list[dict[str, str]]:
    from storyboard_scene_continuity_v2 import validate_approved_versions
    try:
        validate_approved_versions(bindings, versions, approved_images)
    except ValueError as exc:
        return [{'code': str(exc), 'path': 'scene_location_approved_images',
                 'message': 'The approved location image changed after scene projection'}]
    shots = segment.get('shots') if isinstance(segment, dict) else None
    if not isinstance(shots, list):
        return [{'code': 'SCENE_SHOTS_REQUIRED', 'path': 'shots', 'message': 'Scene shots required'}]
    issues = []
    for i, shot in enumerate(shots):
        if not isinstance(shot, dict):
            continue
        key = shot.get('scene_instance_key')
        expected = bindings.get(key, [])
        visible = shot.get('visible_asset_ids')
        visible = visible if isinstance(visible, list) else []
        actual = [aid for aid in visible if isinstance(aid, str) and aid.startswith('LOC_')]
        close = shot.get('shot_scale') == 'close_up' and shot.get('scene_image_required') is not True
        if close and not any(isinstance(aid, str) and aid.startswith(('LOOK_', 'CHR_')) for aid in visible):
            close = False  # A landscape/object close-up cannot claim the person exception.
        if (expected and actual != expected and not (close and not actual)) or (not expected and actual):
            issues.append({'code': 'SCENE_CONTINUITY_REFERENCE',
                           'path': f'shots[{i}].visible_asset_ids',
                           'message': 'Location image does not match the projected source place; compare native source coordinates and location evidence before correcting the shot',
                           'scene_instance_key':key,'expected_location_asset_ids':list(expected),
                           'actual_location_asset_ids':actual,
                           'pure_person_close_up_exception':close})
    return issues
