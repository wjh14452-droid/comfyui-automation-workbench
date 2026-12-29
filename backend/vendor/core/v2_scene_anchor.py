"""Keep unreferenced scene appearance identical across consecutive storyboard segments.

An instance is a run of source paragraphs under one scene heading, not merely a
location name. The anchor describes fixed scenery; action and mutable state stay
in each shot's video_direction and end_state.
"""
from __future__ import annotations

from typing import Any

from storyboard_cursor import position


class SceneAnchorError(ValueError):
    """Exact executable leaves and allowed source IDs for one API repair."""
    def __init__(self, diagnostics):
        self.diagnostics = diagnostics
        super().__init__('; '.join(item['message'] for item in diagnostics))


def source_scene_ids(blocks: list[dict[str, Any]], episode_id: str,
                     location_asset_ids_by_paragraph: dict[str, list[str]] | None = None) -> list[str]:
    """Assign a stable source-local scene ID to every nonempty production block."""
    current = f'{episode_id}:opening'
    location_key = ''
    base_ids = []
    for block in blocks:
        kind = block.get('kind')
        key = str(block.get('scene_context_key') or '').strip()
        if kind == 'scene':
            current = f"{episode_id}:{block['id']}"
            location_key = key
        elif key and location_key and key != location_key:
            # An explicit place change without a formal heading is still a
            # new source scene. Repeating the same named place is not.
            current = f"{episode_id}:{block['id']}"
            location_key = key
        elif key and not location_key:
            location_key = key
        base_ids.append(current)

    # A persisted original-script import may have no scene headings or place
    # keys. Exact LOCATION evidence can then mark source-grounded boundaries
    # without changing the original text or guessing from prose.
    if location_asset_ids_by_paragraph:
        result = []
        current = None
        prior_base = None
        active_location = None
        for block, base_id in zip(blocks, base_ids):
            paragraph_ref = f"{episode_id}:{block.get('id', '')}"
            values = location_asset_ids_by_paragraph.get(paragraph_ref, [])
            unique = list(dict.fromkeys(x for x in values if isinstance(x, str))) if isinstance(values, list) else []
            evidenced_location = unique[0] if len(unique) == 1 else None
            if current is None or base_id != prior_base:
                current = base_id
                active_location = evidenced_location
            elif evidenced_location is not None and evidenced_location != active_location:
                current = f"{episode_id}:{block['id']}"
                active_location = evidenced_location
            result.append(current)
            prior_base = base_id
        return result

    # Internal location-aware IDs are an ephemeral projection carried through
    # generation, validation and repair; the immutable source text stays intact.
    projected = [block.get('_scene_location_instance_key') for block in blocks]
    if projected and all(isinstance(value, str) and value for value in projected):
        return projected
    return base_ids


def _consumed_ids(blocks: list[dict[str, Any]], ids: list[str], start: Any,
                  end: Any) -> list[str]:
    start_index, _ = position(start, blocks)
    end_index, end_offset = position(end, blocks)
    stop = min(len(blocks), end_index + bool(end_offset))
    return list(dict.fromkeys(ids[start_index:stop]))


def stabilize_scene_anchors(segment: dict[str, Any], previous_end_state: dict[str, Any],
                            *, episode_id: str, blocks: list[dict[str, Any]],
                            start_cursor: Any, end_cursor: Any,
                            explicit_cross_episode: bool = False,
                            preserve_ai_prose: bool = False) -> dict[str, Any]:
    """Copy the exact prior anchor for a continuing unbound scene.

    The model identifies the source scene in each shot. Source block IDs limit
    the legal choices; a single-scene interval can be filled deterministically.
    No LOC reference means the anchor is carried as prompt text instead.
    """
    shots = segment.get('shots')
    ending = segment.get('end_state')
    if not isinstance(shots, list) or not shots or not isinstance(ending, dict):
        raise ValueError('Scene anchors require shots and end_state')
    ids = source_scene_ids(blocks, episode_id)
    # Legacy imported drafts may be plain text without paragraph blocks.
    # They have no source scene heading to split, so use one episode-local
    # implicit scene while preserving their existing integer cursor contract.
    allowed = _consumed_ids(blocks, ids, start_cursor, end_cursor) if blocks else [f'{episode_id}:opening']
    if not allowed:
        raise ValueError('Scene anchor has no consumed production scene')
    previous = previous_end_state if isinstance(previous_end_state, dict) else {}
    prior_id = previous.get('scene_instance_key')
    prior_description = previous.get('scene_base_description')
    anchors: dict[str, str] = {}
    if isinstance(prior_id, str) and prior_id in allowed and isinstance(prior_description, str) and prior_description.strip():
        anchors[prior_id] = prior_description.strip()
    elif explicit_cross_episode and isinstance(prior_description, str) and prior_description.strip():
        # The prior episode's validated continuation has already passed the
        # location-key and explicit-script checks. Adopt its visual anchor for
        # this episode's new source-local instance, not its old instance ID.
        opening_id = ids[0] if ids else allowed[0]
        anchors[opening_id] = prior_description.strip()
        first_scene = next((index for index, block in enumerate(blocks)
                            if block.get('kind') == 'scene'), None)
        if first_scene is not None:
            opening_key = str(blocks[0].get('scene_context_key') or '').strip()
            scene_key = str(blocks[first_scene].get('scene_context_key') or '').strip()
            if opening_key and opening_key == scene_key:
                anchors[ids[first_scene]] = prior_description.strip()
    invalid = [{'code':'SCENE_ANCHOR','path':f'shots[{index}].scene_instance_key',
        'message':f'Shot {index + 1} must use a consumed source scene_instance_key; allowed IDs: {allowed}',
        'allowed_scene_instance_keys':list(allowed)} for index, shot in enumerate(shots)
        if isinstance(shot,dict) and shot.get('scene_instance_key') not in allowed
        and (shot.get('scene_instance_key') or len(allowed)!=1)]
    if invalid:raise SceneAnchorError(invalid)
    normalized_shots = []
    for index, shot in enumerate(shots):
        if not isinstance(shot, dict):
            raise ValueError(f'Shot {index + 1} is not an object')
        item = dict(shot)
        scene_id = item.get('scene_instance_key')
        if not scene_id and len(allowed) == 1:
            scene_id = allowed[0]
        if not isinstance(scene_id, str) or scene_id not in allowed:
            raise ValueError(f'Shot {index + 1} must use a consumed source scene_instance_key')
        item['scene_instance_key'] = scene_id
        visible = item.get('visible_asset_ids')
        if not isinstance(visible, list):
            raise ValueError(f'Shot {index + 1} requires visible_asset_ids')
        if any(isinstance(asset_id, str) and asset_id.startswith('LOC_') for asset_id in visible):
            item.pop('scene_base_description', None)
        else:
            proposed = item.get('scene_base_description')
            description = (proposed if preserve_ai_prose and isinstance(proposed,str) and proposed.strip() else anchors.get(scene_id))
            if description is None:
                proposed = item.get('scene_base_description')
                if isinstance(proposed, str) and proposed.strip():
                    description = proposed.strip()
                elif len(allowed) == 1 and isinstance(ending.get('scene_context'), str) and ending['scene_context'].strip():
                    # Compatibility with older schema-2 Mock outputs. The
                    # active Skill supplies a purpose-written static anchor.
                    description = ending['scene_context'].strip()
                else:
                    raise ValueError(f'Shot {index + 1} needs a fixed scene_base_description')
                anchors[scene_id] = description
            item['scene_base_description'] = description
        normalized_shots.append(item)
    final_shot = normalized_shots[-1]
    normalized_end = dict(ending)
    normalized_end['scene_instance_key'] = final_shot['scene_instance_key']
    if 'scene_base_description' in final_shot:
        normalized_end['scene_base_description'] = final_shot['scene_base_description']
    elif final_shot['scene_instance_key'] in anchors:
        # A LOC-bound bridge segment can still carry an earlier textual anchor
        # to the next segment if the reference is not bound there.
        normalized_end['scene_base_description'] = anchors[final_shot['scene_instance_key']]
    else:
        normalized_end.pop('scene_base_description', None)
    normalized_end['_scene_anchor_contract'] = 1
    return {**segment, 'shots': normalized_shots, 'end_state': normalized_end}
