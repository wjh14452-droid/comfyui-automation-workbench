"""Read the current locked relationship references of an image asset."""

import json

from . import native
from .store import FlowError


def read_usage(store, project_id, asset_id):
    from .storyboard_input_projection import scene_reference_index

    with store.read_context():
        db = store.connection
        project = db.execute("""
            SELECT json_extract(document,'$.assets') assets,
                   json_extract(document,'$.relationships') relationships,
                   json_extract(document,'$.relationship_binding') binding,
                   json_extract(document,'$.draft.confirmed_version') confirmed_version
            FROM projects
            WHERE id=? AND json_extract(document,'$.deleted_at') IS NULL
        """, (project_id,)).fetchone()
        if not project:
            raise FlowError('NOT_FOUND', '项目不存在。', 404)
        assets = json.loads(project['assets'] or '[]')
        asset = next((item for item in assets if isinstance(item, dict) and item.get('asset_id') == asset_id), None)
        if not asset:
            raise FlowError('NOT_FOUND', '资产不存在。', 404)
        binding = json.loads(project['binding'] or '{}')
        current = bool(project['confirmed_version'] and binding == {
            'draft': project['confirmed_version'], 'assets': native.digest(assets),
        })
        locked = []
        if current:
            index = scene_reference_index({
                'assets': assets, 'relationships': json.loads(project['relationships'] or '{}'),
            }, asset_id=asset_id)
            locked = index['by_asset'].get(asset_id, [])
    return {'asset_id': asset_id, 'asset_type': asset.get('asset_type'),
            'locked_relationships_current': current, 'locked_scenes': locked}
