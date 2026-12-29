"""Scene-scoped coverage accounting. The model decides identity; we verify references."""
import re

from .missing_look import _name_key, _source_blocks, definition, look_options
from .native import digest as _digest

CONTRACT = 'R52_CATALOG_COVERAGE_V1'
RESOLUTIONS = ('visual_person', 'voice_only', 'collective_voice', 'background_only',
               'location', 'not_required', 'unresolved')


def source_fingerprint(sources):
    return _digest(sources)


def _scenes(sources):
    from .native import scene_header_hints
    from .catalog_scope_evidence import _heading_places
    for episode, indexed in _source_blocks(sources).items():
        blocks = list(indexed.values())
        headers = {h['paragraph_id'] for h in scene_header_hints(blocks)}
        starts = [0] + [i for i, b in enumerate(blocks) if i and
                        (b.get('kind') == 'scene' or b['id'] in headers)]
        for start, end in zip(starts, starts[1:] + [len(blocks)]):
            rows = blocks[start:end]
            if not rows:
                continue
            first = rows[0]
            yield episode, first['id'], rows, _heading_places(first,indexed)


def review_items(sources):
    """One obligation per source scene/label, not per global character name."""
    items = []
    for episode, scene, rows, places in _scenes(sources):
        scene_hash = _digest(rows)
        evidence = [episode + ':' + r['id'] for r in rows]
        labels = {}
        for row in rows:
            if row.get('analysis_only') or row.get('uncertain'):
                continue
            name=row.get('speaker') if row.get('kind')=='dialogue' else None
            # Mixed action + explicitly addressed speech retains its source line.
            # Scene metadata/Cast lists are not scanned as dialogue.
            if not name and row.get('kind')=='action':
                text=str(row.get('text') or '').lstrip('▲△●◆ \t')
                match=re.match(r'^([^：:()（）\n]{1,40})[（(]对[^()（）\n]+[）)][：:]\s*\S',text)
                if match:name=match.group(1).strip()
            key = _name_key(name)
            if key:
                heading=str(row.get('text') or '').split('：',1)[0].split(':',1)[0]
                marked=re.search(r'[（(][^）)]*(?:\bOS\b|\bVO\b|画外|内心|心声|电话)[^）)]*[）)]',str(name)+' '+heading,re.IGNORECASE)
                voice_hint=marked.group() if marked else ''
                labels.setdefault((key,voice_hint), {'source_name': name, 'voice_hint':voice_hint,'source_evidence_ids': []})[
                    'source_evidence_ids'].append(episode + ':' + row['id'])
        for label, data in labels.items():
            items.append(dict(code='UNLINKED_SOURCE_SPEAKER', episode_ids=[episode], scene_id=scene,
                              scene_evidence_ids=evidence, source_hash=scene_hash, **data))
        for place in places:
            items.append(dict(code='SCENE_LOCATION_REVIEW', episode_ids=[episode], scene_id=scene,
                              source_name=place, scene_evidence_ids=evidence, source_hash=scene_hash,
                              source_evidence_ids=[episode + ':' + scene]))
    for item in items:
        item['review_id'] = 'CR_' + _digest([item['code'], item['episode_ids'], item['scene_id'],
                                            item['source_name'], item.get('voice_hint',''), item['source_hash']])[:24]
    return items


def _asset_binding(asset):
    # Scope additions do not invalidate already resolved scenes; identity/design changes do.
    from .catalog_repair import _without_evidence_scope
    return _digest(_without_evidence_scope(asset))


def _available_looks(item, person, catalog):
    allowed=set(look_options(catalog).get(person,[]))
    result=[]
    for asset in catalog:
        if asset.get('asset_id') not in allowed:continue
        usage=definition(asset).get('usage_rules') or {}
        episodes=usage.get('episode_ids') or []
        if not episodes or set(item['episode_ids'])<=set(episodes):result.append(asset['asset_id'])
    return result


INSTRUCTION = (
    '\ncoverage_questions是按原稿场次核对的清单。对每个review_id在coverage_decisions返回一次处理结论，'
    '只写编号、resolution、asset_ids、source_evidence_ids和简短reason，不复述剧情或设计。'
    '同名职务跨场不证明同一人；同场别人的台词只作上下文，不能把提及的人当作说话人或出镜人物。'
    'visual_person用于实际出镜的独立说话人，绑定唯一CHARACTER及所属LOOK；voice_only用于仅发声身份，只绑CHARACTER，不选服装。'
    '匿名观众等未指定个体的发声用collective_voice，保留原对白与声音，不推定齐声人数、不编固定人脸。'
    'background_only仅适用于无独立对白的临时背景；不得用它抹掉独立说话人。'
    'location绑定本场真实物理空间的LOCATION，可复用同一地点，不能用本集另一场地点代替。'
    'not_required必须说明原文依据，例如系统提示声不建人物或无实际空间的转场；不能把有独立出镜对白的人标作无需处理。'
    '不确定用unresolved并说明具体缺少什么证据，不猜身份、不借无关造型。'
    '资产新增和更新仍按原有字段提交；结论仅引用最终目录中确实存在的编号。未处理项保留待接续，不能用空数组确认全部完成。')

DECISION_BOUNDARIES = (
    '\n每条结论只对应清单中的一个原样review_id，不得用分号、逗号或其他形式拼接编号。'
    '同一人物跨场可以复用资产ID，但不能合并不同核对编号的结论。'
    '人物结论asset_ids只含一个CHARACTER及其所属LOOK，不含LOCATION、PROP或其他人物；'
    '地点结论只含LOCATION。证据只取该条问题所属场次，并包含该条source_evidence_ids中的原文。'
    '例如人物问题A与地点问题B须分别返回两项，不能合成一项人物加地点的结论。')


def attach_review(request, catalog, sources, decisions=()):
    """Remove the retired local coverage-review protocol from a request."""
    for key in ('catalog_review_contract', 'catalog_review_items',
                'catalog_review_previous', 'catalog_review_mode'):
        request.pop(key, None)
    request.get('payload', {}).pop('coverage_questions', None)
    schema = request.get('response_format', {}).get('json_schema', {}).get('schema', {})
    schema.get('properties', {}).pop('coverage_decisions', None)
    if 'required' in schema:
        schema['required'] = [key for key in schema['required'] if key != 'coverage_decisions']
    for field in ('system', 'catalog_business_system'):
        if field in request:
            request[field] = (request[field].replace(INSTRUCTION, '').replace(DECISION_BOUNDARIES, '')
                .replace('根对象含new_assets、existing_updates和coverage_decisions，不加标记',
                         '根对象只含new_assets和existing_updates，不加标记')
                .replace('必须包含new_assets、existing_updates和coverage_decisions三个数组',
                         '必须包含new_assets和existing_updates两个数组')
                .replace('{"new_asset_operations":[],"existing_update_operations":[],"coverage_decisions":[]}。',
                         '{"new_asset_operations":[],"existing_update_operations":[]}。'))
    return request

def model_review_summary(sources=()):
    """No local review is required; this is not an independent quality pass."""
    return {'decisions': [], 'pending': [], 'source_fingerprint': source_fingerprint(sources),
            'errors': [], 'complete': True, 'semantic_authority': 'api',
            'local_semantic_review': False}


def accept_review(request, rows, catalog, sources, previous=()):
    return model_review_summary(sources)
