"""Scope normalization and repair to the catalog's visual-reference marker."""

import json

from .catalog_task_contract import CatalogValidationError, CONTRACT as TASK_CONTRACT
from .response_schemas import obj as _object
from .snapshot_copy import copy_data

FIELD = 'visual_reference_required'
REPAIR = 'R52_CATALOG_VISUAL_MARKER_REPAIR_V1'
CATEGORY = 'visual_marker_conflict'


def _marker(value):
    if type(value) is bool or value is None:
        return value
    if isinstance(value, str) and value in ('true', 'false'):
        return value == 'true'
    raise ValueError('unknown visual marker representation')


def normalize(wire, audit, *, allow_conflicts=False):
    """Merge only boolean aliases and empty placeholders when they agree."""
    result = copy_data(wire)
    conflicts = []
    for index, asset in enumerate(result.get('new_assets', [])):
        if asset.get('asset_type') != 'CHARACTER':
            continue
        definition = asset.get('definition')
        if not isinstance(definition, dict) or FIELD not in definition:
            continue
        extras = definition.get('_extra_fields') or []
        markers = [item for item in extras if item.get('key') == FIELD]
        if not markers:
            continue
        try:
            values = [_marker(definition[FIELD])]
            values.extend(_marker(json.loads(item['value_json'])) for item in markers)
        except (TypeError, ValueError):
            continue  # Leave unsupported representations to the strict decoder.
        booleans = {value for value in values if value is not None}
        path = f'$.new_assets[{index}].definition.{FIELD}'
        if len(booleans) > 1:
            conflicts.append({'code':'CATALOG_VISUAL_MARKER_CONFLICT','path':path,'asset_id':asset.get('asset_id'),
                              'index':index,'typed':definition[FIELD],'message':
                              f"已有回执的人物 {asset.get('asset_id')} 同时标记了需要和不需要参考图"})
            continue
        definition[FIELD] = next(iter(booleans), None)
        definition['_extra_fields'] = [item for item in extras if item.get('key') != FIELD]
        audit.append(f'{path}:boolean_marker_normalized')
    if conflicts and not allow_conflicts:
        raise CatalogValidationError(CATEGORY, conflicts, 'targeted_repair')
    return result, conflicts


def is_failure(job):
    request = job.get('request') or {}
    if request.get('catalog_visual_marker_repair') or request.get('catalog_patch_contract'):
        return False
    validation = job.get('catalog_validation') or {}
    return (validation.get('category') == CATEGORY
            or 'typed and extra collision: visual_reference_required' in str(job.get('error') or ''))


def build(original_request, raw):
    from .catalog_contract import COMPACT_CONTRACT, COMPACT_SCHEMA, matches, nullable
    from .response_json import decode_response
    if original_request.get('catalog_wire_contract') != COMPACT_CONTRACT:
        raise ValueError('保留回执不是支持字段修复的紧凑目录格式。')
    wire, _ = decode_response(raw)
    schema=original_request.get('response_format',{}).get('json_schema',{}).get('schema',COMPACT_SCHEMA)
    if not matches(wire, schema):
        raise ValueError('目录回执还有其他结构问题，不能只修复标记。')
    candidate, conflicts = normalize(wire, [], allow_conflicts=True)
    if not conflicts:
        raise ValueError('原回执没有需要重新判断的参考图标记，可先尝试本地装配。')
    ids = [row['asset_id'] for row in conflicts]
    if any(not isinstance(x, str) or not x for x in ids) or len(ids) != len(set(ids)):
        raise ValueError('待修人物编号无法唯一定位。')
    sources = original_request['payload']['confirmed_sources']
    targets = [
        {'asset_id':row['asset_id'],'name':candidate['new_assets'][row['index']].get('name'),
         'description':candidate['new_assets'][row['index']].get('description'),
         'original_evidence':candidate['new_assets'][row['index']].get('evidence'),
         'direct_value':row['typed']}
        for row in conflicts
    ]
    item = _object({'asset_id':{'type':'string','enum':ids}, FIELD:nullable({'type':'boolean'}),
                    'evidence_ref':nullable({'type':'string'})})
    response_format = {'type':'json_schema','json_schema':{'name':'r52_catalog_visual_marker',
        'strict':True,'schema':_object({'markers':{'type':'array','items':item}})}}
    return {
        'system': '回看本批原文，只修复 markers_to_check 的参考图必要性。明确可见且需要参考图时填true；'
                  '仅画外发声、被提及或原文明确不需要时填false。每人逐字给出一条支持结论的本批正文证据，形如EP001:P000003。'
                  '每个人物编号返回一次。证据不足时，参考图标记和evidence_ref均填null。'
                  '不得调整人员身份、资产定义、剧情或其他字段。只返回markers。',
        'payload': {'task':'plan_catalog_visual_marker_repair','confirmed_sources':sources,'markers_to_check':targets},
        'response_format':response_format,'catalog_visual_marker_repair':REPAIR,
        'catalog_task_contract':{**(original_request.get('catalog_task_contract') or {}),'id':TASK_CONTRACT,'mode':'repair'},
        'original_request':original_request,'marker_candidate':candidate,
        'marker_targets':{row['asset_id']:row['index'] for row in conflicts},
    }


def apply(request, response):
    from .missing_look import _source_blocks
    targets = request['marker_targets']
    blocks = _source_blocks(request['payload']['confirmed_sources'])
    rows = response.get('markers') if isinstance(response, dict) and set(response) == {'markers'} else None
    if not isinstance(rows, list):
        raise ValueError('参考图标记补修格式无效。')
    result = copy_data(request['marker_candidate'])
    seen = set()
    unresolved = []
    for row in rows:
        if not isinstance(row, dict) or set(row) != {'asset_id',FIELD,'evidence_ref'}:
            raise ValueError('参考图标记补修只允许变更指定字段。')
        aid, value, evidence = row['asset_id'], row[FIELD], row['evidence_ref']
        if not isinstance(aid, str) or aid not in targets or aid in seen:
            raise ValueError('参考图标记补修引用了未知人物或重复字段。')
        seen.add(aid)
        if value is None and evidence is None:
            unresolved.append(aid)
            continue
        if type(value) is not bool:
            raise ValueError('参考图标记只能为布尔值，未决时标记和证据均须为空。')
        parts = evidence.split(':', 1) if isinstance(evidence, str) else []
        block = blocks.get(parts[0],{}).get(parts[1]) if len(parts)==2 else None
        if not block or block.get('kind') in ('blank','episode') or not (block.get('text') or '').strip():
            raise ValueError('参考图标记补修缺少本批正文证据。')
        asset = result['new_assets'][targets[aid]]
        definition = asset['definition']
        from .missing_look import _evidence
        names = [asset.get('name'),definition.get('source_name'),*(definition.get('aliases') or [])]
        if (evidence not in _evidence(asset,blocks) and not any(
            isinstance(name,str) and name.strip() and
            (name == block.get('speaker') or name in block.get('text','')) for name in names)):
            raise ValueError('参考图标记补修所引段落无法关联到该人物。')
        definition[FIELD] = value
        definition['_extra_fields'] = [item for item in definition['_extra_fields'] if item['key'] != FIELD]
    if seen != set(targets) or unresolved:
        raise ValueError('部分人物的参考图标记仍未确认。暂存目录已保留。')
    return result
