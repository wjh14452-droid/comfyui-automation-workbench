"""Recover a frozen scene's missing prop assignment from issued source evidence.

This module neither recognizes props from prose nor changes inventory or shots.
A selected catalogue reference plus a unique visual source anchor is required.
"""
import re


def _anchors(asset, episode_id):
    from .assets import definition
    if asset.get('asset_type') != 'PROP':
        return set()
    try:
        data = definition(asset)
    except (ValueError, TypeError):
        return set()
    usage = data.get('usage_rules')
    if data.get('independent_image_required') is not True or not isinstance(usage, dict):
        return set()
    refs = usage.get('evidence_paragraph_ids')
    if not isinstance(refs, list):
        return set()
    prefix = episode_id + ':'
    return {ref[len(prefix):] for ref in refs if isinstance(ref, str) and ref.startswith(prefix)
            and re.fullmatch(r'P[0-9]+', ref[len(prefix):])}


def selected_ids(project):
    rows = (project.get('prop_selection') or {}).get('selected')
    if not isinstance(rows, list):
        return None
    return {row['asset_id'] for row in rows if isinstance(row, dict)
            and isinstance(row.get('asset_id'), str)}


def source_additions(request, *, selected_ids=None):
    payload = request['payload']
    episode_id = payload.get('episode_id')
    episode = (payload.get('formal_scene_relationships') or {}).get('episode') or {}
    scenes = episode.get('scenes') or []
    if (not isinstance(episode_id, str) or not scenes or episode.get('unresolved')
            or any((payload.get('input_unresolved_hints') or {}).values())
            or any(not isinstance(scene.get('prop_refs'), list) for scene in scenes)):
        return []
    # When selection metadata is unavailable (older receipts), only reuse an
    # already selected prop in this episode, never activate a mere candidate.
    eligible = ({ref for s in scenes for ref in s['prop_refs']} if selected_ids is None
                else set(selected_ids))
    units = {u['paragraph_id'] for u in payload.get('source_units', []) if u.get('kind') == 'action'
             and not u.get('analysis_only') and isinstance(u.get('text'), str) and u['text'].strip()}
    by_paragraph = {}
    for scene in scenes:
        for ref in set(scene.get('source_paragraph_ids') or []) & units:
            by_paragraph.setdefault(ref, []).append(scene)
    from .scene_prop_facts import visual_index
    blocks=[dict(row,id=row['paragraph_id']) for row in payload.get('source_units',[]) if row.get('paragraph_id')]
    facts=visual_index(payload.get('asset_roster',[]),
                       [{'episode_id':episode_id,'draft':{'blocks':blocks}}],eligible)
    result = {}
    for asset in payload.get('asset_roster', []):
        prop = asset.get('asset_id')
        if prop not in eligible:
            continue
        for anchor in sorted(_anchors(asset, episode_id) & units):
            # Catalogue anchors can include context immediately before a
            # memory. Require the physical item in the action itself.
            if prop in facts and episode_id+':'+anchor not in facts[prop][0]:
                continue
            matches = by_paragraph.get(anchor) or []
            if len(matches) != 1 or prop in matches[0]['prop_refs']:
                continue
            scene_id = matches[0]['scene_id']
            entry = result.setdefault((scene_id, prop), {
                'scene_id': scene_id, 'prop_ref': prop, 'source_paragraph_ids': [],
                'repair_stage': 'scene_relationship',
            })
            entry['source_paragraph_ids'].append(anchor)
    return list(result.values())


def project_bound_assets(payload,selected):
    """Once additions are resolved, align the director's choices with the schema."""
    if selected is None or any((payload.get('input_unresolved_hints') or {}).values()):return
    episode=(payload.get('formal_scene_relationships') or {}).get('episode') or {}
    scenes=episode.get('scenes')
    if not scenes or episode.get('unresolved') or not all(isinstance(s.get('prop_refs'),list) for s in scenes):return
    refs={r for s in scenes for r in s['prop_refs']}
    roster=payload.get('asset_roster') or []
    if not refs<=selected or not refs<={a.get('asset_id') for a in roster if a.get('asset_type')=='PROP'}:return
    from .catalog_system_screen import is_system_screen
    payload['asset_roster']=[a for a in roster if a.get('asset_type')!='PROP'
                              or a.get('asset_id') in refs or is_system_screen(a)]


def apply(scene, assets, episode_id, repair, *, eligible):
    """Revalidate the exact references under the project write lock."""
    prop = repair['prop_ref']
    allowed = scene.get('prop_refs')
    refs = set(repair.get('source_paragraph_ids') or [])
    if (prop not in eligible or not isinstance(allowed, list) or prop in allowed or not refs
            or not refs <= set(scene.get('source_paragraph_ids') or [])
            or not refs <= _anchors(assets.get(prop, {}), episode_id)):
        return False
    allowed.append(prop)
    return True
