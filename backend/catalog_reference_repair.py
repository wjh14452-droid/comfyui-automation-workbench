"""Repair only invalid source citations in a retained catalog response."""

from .catalog_evidence import evidence_lists, is_reference, normalize_catalog_evidence
from .catalog_task_contract import CONTRACT as TASK_CONTRACT
from .missing_look import _source_blocks
from .response_schemas import obj as _object
from .snapshot_copy import copy_data


CONTRACT = 'R52_CATALOG_REFERENCE_REPAIR_V1'


def is_reference_failure(job):
    return ((job.get('catalog_validation') or {}).get('category') == 'invalid_evidence'
            and not (job.get('request') or {}).get('catalog_reference_repair'))


def _valid_replacements(sources):
    blocks = _source_blocks(sources)
    return {
        episode + ':' + paragraph
        for episode, rows in blocks.items()
        for paragraph, block in rows.items()
        if block.get('kind') not in ('blank', 'episode') and (block.get('text') or '').strip()
    }


def build(original_request, raw, *, candidate_is_decoded=False, existing_catalog=()):
    """Keep the full candidate locally. Send the source and affected fields only."""
    from .response_json import decode_response
    obj = raw if isinstance(raw, dict) else decode_response(raw)[0]
    if original_request.get('catalog_review_contract'):
        raise ValueError('覆盖核对回执需保留独立核对流程。')
    if original_request.get('catalog_wire_contract') and not candidate_is_decoded:
        from .catalog_contract import decode_catalog
        obj, _ = decode_catalog(obj, original_request['catalog_wire_contract'])
    if (not isinstance(obj, dict) or set(obj) != {'new_assets', 'existing_updates'}
            or any(not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows)
                   for rows in obj.values())):
        raise ValueError('原回执中的资产增量无法复用。')

    sources = original_request['payload']['confirmed_sources']
    candidate, normalizations, unresolved = normalize_catalog_evidence(obj, sources)
    invalid = {row['original'] for row in unresolved}
    eligible = _valid_replacements(sources)
    if not invalid or not eligible:
        raise ValueError('未找到可修复的引用，或本批没有可引用的正文段落。')

    existing = {asset['asset_id']: asset for asset in existing_catalog}
    targets = {}
    reported_fields = []
    for path, refs in evidence_lists(candidate):
        bad = list(dict.fromkeys(ref for ref in refs if isinstance(ref, str) and ref in invalid))
        if not bad:
            continue
        asset = candidate[path[0]][path[1]]
        locked = existing.get(asset.get('asset_id'), {})
        key = f'R{len(targets) + 1:04}'
        valid = [ref for ref in refs if isinstance(ref, str) and ref in eligible]
        holder = asset
        for part in path[2:-1]:
            holder = holder[part]
        targets[key] = {'path': path, 'invalid': bad, 'has_valid': bool(valid)}
        reported_fields.append({
            'id': key,
            'asset_id': asset.get('asset_id'),
            'name': asset.get('name') or locked.get('name'),
            'asset_type': asset.get('asset_type') or locked.get('asset_type'),
            'description': asset.get('description') or locked.get('description'),
            'field': '.'.join(str(part) for part in path[2:]),
            'field_description': holder.get('description'),
            'invalid_refs': bad,
            'valid_refs': valid,
        })

    repair_format = _object({'reference_fixes': {'type': 'array', 'items': _object({
        'id': {'type': 'string'},
        'replacement_refs': {'type': 'array', 'items': {'type': 'string'}},
    })}})
    system = (
        '只为 reference_fields 指定的资产证据字段改正错误引用。'
        'confirmed_sources 是本批唯一可引用的原文。逐字复制集号和段落编号，中间用冒号。'
        '按资产名称、描述和字段含义选择确实支持该资产或事实的段落；只引用正文、场标题或对白，不用空行或集标题充当证据。'
        '每个 id 返回一条，不重写资产、集数范围、描述、设计或其他字段。'
        '已有 valid_refs 会由工作台保留。它们已足够时 replacement_refs 可为空；'
        '否则只给最少的有效原文依据。如果确实找不到依据，返回空数组让工作台保留未决。'
        '只返回一个含 reference_fixes 数组的 JSON 对象。'
    )
    return {
        'system': system,
        'payload': {'task': 'plan_catalog_reference_repair', 'confirmed_sources': sources,
                    'reference_fields': reported_fields},
        'response_format': {'type': 'json_schema', 'json_schema': {
            'name': 'r52_catalog_reference_repair', 'strict': True, 'schema': repair_format}},
        'catalog_reference_repair': CONTRACT,
        'catalog_task_contract': {**(original_request.get('catalog_task_contract') or {}),
                                  'id': TASK_CONTRACT, 'mode': 'repair'},
        'candidate_before_reference_repair': candidate,
        'reference_targets': targets,
        'reference_normalizations': normalizations,
        'original_request': original_request,
    }


def merge(request, response):
    """Apply a patch to named evidence lists without exposing asset mutation."""
    targets = request['reference_targets']
    rows = response.get('reference_fixes') if isinstance(response, dict) else None
    if not isinstance(rows, list) or set(response) != {'reference_fixes'}:
        raise ValueError('引用补修只允许返回 reference_fixes。')
    fixes = {}
    allowed = _valid_replacements(request['payload']['confirmed_sources'])
    for row in rows:
        if not isinstance(row, dict) or set(row) != {'id', 'replacement_refs'}:
            raise ValueError('引用补修含不支持的字段。')
        key = row['id']
        if not isinstance(key, str) or key not in targets or key in fixes:
            raise ValueError('引用补修的字段编号未知或重复。')
        refs = row['replacement_refs']
        if (not isinstance(refs, list)
                or any(not is_reference(ref) or ref not in allowed for ref in refs)
                or len(set(refs)) != len(refs)):
            raise ValueError('引用补修仍含本批无法定位的正文段落，结果未应用。')
        if not refs and not targets[key]['has_valid']:
            raise ValueError('引用补修未找到可替换的原文依据，结果未应用。')
        fixes[key] = refs
    if set(fixes) != set(targets):
        raise ValueError('引用补修未覆盖全部待修字段，结果未应用。')

    candidate = copy_data(request['candidate_before_reference_repair'])
    for key, target in targets.items():
        path = target['path']
        holder = candidate
        for part in path[:-1]:
            holder = holder[part]
        field = path[-1]
        invalid = set(target['invalid'])
        kept = [ref for ref in holder[field] if not isinstance(ref, str) or ref not in invalid]
        insertion = next(i for i, ref in enumerate(holder[field])
                         if isinstance(ref, str) and ref in invalid)
        replacements = [ref for ref in fixes[key] if ref not in kept]
        holder[field] = kept[:insertion] + replacements + kept[insertion:]
    return candidate
