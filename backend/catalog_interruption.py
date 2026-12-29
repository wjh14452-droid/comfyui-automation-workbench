"""Diagnose complete catalog review rows inside an interrupted JSON response.

Never complete JSON, publish partial assets, infer identities, or retry a request.
"""
import json


def complete_array_prefixes(raw):
    if not isinstance(raw, str):
        return {}
    decoder = json.JSONDecoder()
    pos = 0
    arrays = {}

    def skip(index):
        while index < len(raw) and raw[index].isspace():
            index += 1
        return index

    pos = skip(pos)
    if pos >= len(raw) or raw[pos] != '{':
        return arrays
    pos += 1
    try:
        while True:
            pos = skip(pos)
            key, pos = decoder.raw_decode(raw, pos)
            if not isinstance(key, str):
                return arrays
            pos = skip(pos)
            if pos >= len(raw) or raw[pos] != ':':
                return arrays
            pos = skip(pos + 1)
            if pos < len(raw) and raw[pos] == '[':
                rows = arrays.setdefault(key, [])
                pos += 1
                while True:
                    pos = skip(pos)
                    if pos < len(raw) and raw[pos] == ']':
                        pos += 1
                        break
                    item, pos = decoder.raw_decode(raw, pos)
                    rows.append(item)
                    pos = skip(pos)
                    if pos < len(raw) and raw[pos] == ',':
                        pos += 1
                    elif pos < len(raw) and raw[pos] == ']':
                        pos += 1
                        break
                    else:
                        return arrays
            else:
                _, pos = decoder.raw_decode(raw, pos)
            pos = skip(pos)
            if pos >= len(raw) or raw[pos] != ',':
                return arrays
            pos += 1
    except (ValueError, TypeError):
        return arrays


def review_contract_issues(request, raw):
    """Only report mechanically proven violations in already complete rows."""
    if not request.get('catalog_review_contract'):
        return []
    from .catalog_review import RESOLUTIONS
    questions = {q['review_id']: q for q in request.get('catalog_review_items', [])}
    arrays = complete_array_prefixes(raw)
    assets = {a.get('asset_id'): a.get('asset_type') for a in
              request.get('payload', {}).get('existing_assets', []) + arrays.get('new_assets', [])
              if isinstance(a, dict) and isinstance(a.get('asset_id'), str)}
    issues = []
    seen = set()
    for index, row in enumerate(arrays.get('coverage_decisions', [])):
        reason = None
        rid = row.get('review_id') if isinstance(row, dict) else None
        if not isinstance(rid, str) or rid not in questions:
            reason = '核对编号不在本次清单，或多个编号被拼接'
        elif rid in seen:
            reason = '同一核对编号重复输出'
        else:
            seen.add(rid)
            q = questions[rid]
            mode = row.get('resolution')
            refs = row.get('source_evidence_ids')
            ids = row.get('asset_ids')
            if mode not in RESOLUTIONS:
                reason = '未知核对结论'
            elif (not isinstance(refs, list) or not refs or any(not isinstance(v, str) for v in refs)
                  or not set(refs).issubset(q['scene_evidence_ids'])
                  or not set(refs).intersection(q['source_evidence_ids'])):
                reason = '核对证据不属于指定场次或未引用待核对原文'
            elif not isinstance(ids, list) or any(not isinstance(v, str) for v in ids):
                reason = '资产编号列表格式错误'
            elif q['code'] == 'SCENE_LOCATION_REVIEW' and mode not in ('location', 'not_required', 'unresolved'):
                reason = '地点核对使用了人物结论'
            elif q['code'] == 'UNLINKED_SOURCE_SPEAKER' and mode == 'location':
                reason = '人物核对使用了地点结论'
            elif mode in ('visual_person', 'voice_only') and any(
                    assets.get(a) not in (None, 'CHARACTER', 'LOOK') for a in ids):
                reason = '人物结论混入地点或道具'
            elif mode == 'location' and any(assets.get(a) not in (None, 'LOCATION') for a in ids):
                reason = '地点结论混入人物或造型'
        if reason:
            issues.append({'row': index, 'review_id': rid if isinstance(rid, str) else None, 'message': reason})
    return issues
