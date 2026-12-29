"""Build a named V2 asset list download without filesystem or DB writes."""
from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any


ASSET_CATEGORIES = {
    'CHARACTER': '人物', 'LOOK': '服装', 'LOCATION': '场景',
    'PROP': '道具', 'VEHICLE': '车辆',
}
CSV_FIELDS = (
    ('asset_id', '资产编号'), ('asset_type', '类型代码'), ('category', '资产类型'),
    ('name', '资产名称'), ('export_name', '规范命名'),
    ('parent_asset_id', '所属人物编号'), ('character_name', '人物名称'),
    ('role_tier', '角色等级'),
)
CSV_COLUMNS = tuple(label for _, label in CSV_FIELDS)
_NAME_SEPARATORS = ' ·-—：:_|'


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ''


def _definition(asset: Mapping[str, Any]) -> Mapping[str, Any]:
    value = asset.get('definition')
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            return {}
    return value if isinstance(value, Mapping) else {}


def _csv_cell(text: str) -> str:
    """Prevent list names from executing as Excel formulas; JSON keeps the text."""
    stripped = re.sub(r'^[\s\ufeff\x00-\x1f\x7f]+', '', text)
    if ((text and (ord(text[0]) < 32 or ord(text[0]) == 127)) or
            stripped[:1] in {'=', '+', '-', '@'}):
        return "'" + text
    return text


def _safe_filename(value: str, fallback: str, limit: int) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', '_', value)
    name = name.strip(' .')[:limit].rstrip(' .') or fallback
    if name.upper().split('.', 1)[0] in {
            'CON', 'PRN', 'AUX', 'NUL',
            *(f'COM{i}' for i in range(1, 10)),
            *(f'LPT{i}' for i in range(1, 10))}:
        name = '_' + name
    return name


def _look_name(original: str, character: str) -> str:
    if not character:
        return original
    clothing = original.strip()
    # Remove an explicit leading character label, never a substring in another
    # name or a character name embedded in the clothing description.
    while clothing.casefold().startswith(character.casefold()):
        rest = clothing[len(character):]
        if rest and rest[:1] not in _NAME_SEPARATORS:
            break
        clothing = rest.lstrip(_NAME_SEPARATORS)
    return character + ('-' + clothing if clothing else '')


def asset_manifest_rows(assets: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    """Project only named list fields, including candidates without images.

    Naming uses existing asset and parent character names; it does not infer
    clothes or script facts. Definitions are inspected only for the stored
    parent ID and role tier, and never included in returned rows.
    """
    if (not isinstance(assets, Sequence) or isinstance(assets, (str, bytes))
            or not assets):
        raise ValueError('当前项目还没有已分析的资产可导出')
    for asset in assets:
        if (not isinstance(asset, Mapping) or not _text(asset.get('asset_id'))
                or not _text(asset.get('asset_type'))):
            raise ValueError('资产清单存在空项或缺少资产编号、类型，无法完整导出')
    by_id = {asset['asset_id']: asset for asset in assets}
    rows = []
    for asset in assets:
        asset_id = asset['asset_id']
        asset_type = asset['asset_type']
        definition = _definition(asset)
        parent_id = _text(asset.get('parent_asset_id')) or _text(definition.get('parent_asset_id'))
        parent = by_id.get(parent_id, {})
        parent_definition = _definition(parent)
        character = (_text(asset.get('name')) if asset_type == 'CHARACTER' else
                     _text(parent.get('name')) if parent.get('asset_type') == 'CHARACTER' else '')
        name = _text(asset.get('name'))
        if asset_type == 'LOOK':
            name = _look_name(name, character)
        category = ASSET_CATEGORIES.get(asset_type, asset_type)
        rows.append({
            'asset_id': asset_id,
            'asset_type': asset_type,
            'category': category,
            'name': name,
            'export_name': _safe_filename('-'.join(part for part in (asset_id, category, name) if part),
                                          asset_id, 160),
            'parent_asset_id': parent_id,
            'character_name': character,
            'role_tier': (_text(definition.get('role_tier')) or _text(asset.get('role_tier'))
                          or _text(parent_definition.get('role_tier'))),
        })
    return rows


def build_asset_manifest_export(
    project_info: Mapping[str, Any],
    production_version: Any,
    registry_status: Any,
    assets: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Return a ZIP containing CSV and JSON of names, IDs and role metadata.

    Legacy production_version/registry_status arguments remain accepted for
    route compatibility. This plain list exports project ID/name and named list
    fields only, regardless of approval or lock status.
    """
    if not isinstance(project_info, Mapping):
        raise ValueError('项目导出信息无效')
    rows = asset_manifest_rows(assets)
    project = {'id': _text(project_info.get('id')), 'name': _text(project_info.get('name'))}
    output = io.StringIO(newline='')
    writer = csv.writer(output, lineterminator='\r\n')
    writer.writerow(CSV_COLUMNS)
    for row in rows:
        writer.writerow([_csv_cell(row[field]) for field, _ in CSV_FIELDS])
    stamp = datetime.now(timezone(timedelta(hours=8)))
    stem = (_safe_filename(project['name'], '项目', 80) + '-资产清单-' +
            stamp.strftime('%Y%m%d-%H%M%S'))
    manifest = {
        'format': 'nailong-v2-asset-manifest',
        'schema_version': 2,
        'exported_at': stamp.isoformat(timespec='seconds'),
        'project': project,
        'asset_count': len(rows),
        'counts_by_type': dict(Counter(row['asset_type'] for row in rows)),
        'assets': rows,
    }
    json_bytes = (json.dumps(manifest, ensure_ascii=False, indent=2,
                             allow_nan=False) + '\n').encode('utf-8')
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr(stem + '.csv', output.getvalue().encode('utf-8-sig'))
        bundle.writestr(stem + '.json', json_bytes)
    return {'filename': stem + '.zip', 'content_type': 'application/zip', 'data': archive.getvalue()}
