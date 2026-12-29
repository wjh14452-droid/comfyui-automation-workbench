"""Bounded validation feedback for the single full-series wardrobe retry."""
import json
import re

from .catalog_task_contract import CatalogValidationError
from .response_json import CONFLICTING_ROOTS, decode_response

_MAX_ISSUES = 16
_MAX_INDEX_ROWS = 32
_MAX_RECEIPT_CHARS = 512_000
_ID = re.compile(r'[A-Za-z0-9_-]{1,100}')
_SCENE_REF = re.compile(r'[A-Za-z0-9_-]{1,30}:[A-Za-z0-9_-]{1,40}')
_STAGES = ('EARLY', 'MIDDLE', 'LATE')
_ERRORS = {
    'WARDROBE_QUOTA': '造型超出人物额度或不满足该场新增条件。按本轮库存、类别和原文依据核对。',
    'WARDROBE_REUSE': '重复或不应另建的造型。核对原文并沿用已有的同款编号。',
    'WARDROBE_SLOT': '编号、人物归属或服装类别与本轮预留槽不符。',
    'WARDROBE_EVIDENCE': '服装或场次引用缺少本轮确认稿中的穿着、出镜或画面依据。',
    'WARDROBE_MIXED': '一条造型包含不同款设计或混入场次衣物状态。按原文拆分或复用。',
    'WARDROBE_DAILY_ASSIGNMENT': '阶段填入了不同人物、不适用或已在另一日常阶段使用的造型。使用本人该阶段的日常编号。',
    'WARDROBE_DAILY_DUPLICATE': '同一主角的三个日常阶段重复使用服装设计。',
    'WARDROBE_RESPONSE_FIELDS': '结果字段不符合本轮完整 JSON 合同。检查要求的顶部字段和各行字段。',
    'WARDROBE_EVENT_SCENE': '特殊装场次编号、适用造型引用或复核范围有误。',
    'WARDROBE_LEAD_REVIEW': '主角复核缺少合法人选或剧情依据，或同一人物重复占用角色。',
    'WARDROBE_LOOK_ID': '新增或引用的造型编号重复、缺失或归属错误。',
    'WARDROBE_STATUS': '新增造型的 definition_status 必须为 LOCKED。',
    'INVALID_JSON': '上轮未交付一个完整且可解析的 JSON 对象。按本轮完整合同重新交付。',
}
_QUOTA_MESSAGES = {
    'series': '超出该人物日常装、特殊装、旧照和场次专用装合计上限。优先复用库存编号。',
    'daily': '超出该人物日常装上限。沿用已登记的适用日常造型。',
}

_EXACT_ERRORS = {
    '全剧服装结果字段与本阶段请求不一致。': 'WARDROBE_RESPONSE_FIELDS',
    '资产目录严格格式不匹配。': 'WARDROBE_RESPONSE_FIELDS',
    '日常装需列出前、中、后三个阶段。': 'WARDROBE_RESPONSE_FIELDS',
    '新造型引用了不在全剧输入中的原文段落。': 'WARDROBE_EVIDENCE',
    '服装收口只允许新增有原文依据的LOOK。': 'WARDROBE_EVIDENCE',
    '本阶段新增日常装只用于主角的剧情阶段。': 'WARDROBE_SLOT',
    '新日常装必须使用本阶段预留的编号。': 'WARDROBE_SLOT',
    '新增日常造型的阶段标记与阶段分配不一致。': 'WARDROBE_SLOT',
    '日常装分配归属不正确或重复。': 'WARDROBE_DAILY_ASSIGNMENT',
    '日常装阶段分配未覆盖全部需出镜主角，或出现未使用的新增LOOK。': 'WARDROBE_DAILY_ASSIGNMENT',
    '特殊装场次复核必须返回数组。': 'WARDROBE_EVENT_SCENE',
    '特殊装场次复核必须包含scene_ref、look_refs和note。': 'WARDROBE_EVENT_SCENE',
    '特殊装场次编号不在待核对范围或重复。': 'WARDROBE_EVENT_SCENE',
    '特殊装场次复核须填写判定说明及适用LOOK编号。': 'WARDROBE_EVENT_SCENE',
    '未核对所有候选场次，或新增特殊装没有关联到已核实的场次。': 'WARDROBE_EVENT_SCENE',
    '请逐项复核全剧主角，未确立的角色填空值。': 'WARDROBE_LEAD_REVIEW',
    '主角复核需提供剧情依据，不能让同一身份占用两个角色。': 'WARDROBE_LEAD_REVIEW',
    '根节点必须是JSON对象': 'INVALID_JSON',
    '带前置说明的响应必须只包含一个完整JSON对象。': 'INVALID_JSON',
    CONFLICTING_ROOTS: 'INVALID_JSON',
}
_LEGACY_PATTERNS = (
    (r'(?P<person_ref>[A-Za-z0-9_-]{1,100}) 的 (?P<stage>EARLY|MIDDLE|LATE) 必须使用本人不同的日常造型，不能用特殊装。', 'WARDROBE_DAILY_ASSIGNMENT'),
    (r'(?P<person_ref>[A-Za-z0-9_-]{1,100}) 三套日常装引用了重复服装设计。', 'WARDROBE_DAILY_DUPLICATE'),
    (r'(?P<scene_ref>[A-Za-z0-9_-]{1,30}:[A-Za-z0-9_-]{1,40}) 特殊装编号缺少该服装在本场适用的原文依据，或编号重复。', 'WARDROBE_EVENT_SCENE'),
    (r'(?P<asset_id>[A-Za-z0-9_-]{1,100})：本人同款造型已存在，请沿用 (?P<related_asset_id>[A-Za-z0-9_-]{1,100})。', 'WARDROBE_REUSE'),
    (r'(?P<asset_id>[A-Za-z0-9_-]{1,100})：已有同类服装 (?P<related_asset_id>[A-Za-z0-9_-]{1,100})，原稿未指明另一款。', 'WARDROBE_REUSE'),
    (r'(?P<asset_id>[A-Za-z0-9_-]{1,100})：同一角色的[^\s]{1,40}已有 (?P<related_asset_id>[A-Za-z0-9_-]{1,100})，沿用其编号。', 'WARDROBE_REUSE'),
    (r'(?P<asset_id>[A-Za-z0-9_-]{1,100})：(?P<person_ref>[A-Za-z0-9_-]{1,100}) 全剧日常、特殊、旧照与场次专用造型合计最多 (?P<limit>[0-9]{1,3}) 套。请复用本人已有编号 [A-Za-z0-9_、-]{1,1500}，按原文保留本场状态。', 'WARDROBE_QUOTA'),
    (r'(?P<asset_id>[A-Za-z0-9_-]{1,100})：角色的日常装已达到 (?P<limit>[0-9]{1,3}) 套，沿用已有日常装。', 'WARDROBE_QUOTA'),
    (r'(?P<asset_id>[A-Za-z0-9_-]{1,100})：(穿脱外层或衣物状态沿用本人的原造型，在本场记录变化。|已有本人造型，另建本场服装须引用明确着装、旧照或闪回的动作或闪回标题。)', 'WARDROBE_REUSE'),
    (r'(?P<asset_id>[A-Za-z0-9_-]{1,100})：(本场专用造型须在场次补缺中引用对应画面的动作或闪回标题。|明确的其他特殊装使用SOURCE_SCENE并提供原文穿着依据。|[^\s]{1,40}须有该角色实际使用这套服装的原稿场次依据。)', 'WARDROBE_EVIDENCE'),
    (r'新增资产编号重复：(?P<asset_id>[A-Za-z0-9_-]{1,100})', 'WARDROBE_LOOK_ID'),
    (r'本次新增资产须填写 definition_status=LOCKED：(?P<asset_id>[A-Za-z0-9_-]{1,100})', 'WARDROBE_STATUS'),
)


def request_id(flow, wire, action, attempt):
    return f"auto:{flow['id']}:wardrobe:{wire}:{action}:{flow.get('retry_count', 0)}:{attempt}"


def current_source(flow, project, previous, episodes):
    frozen = (project.get('planning_staging') or {}).get('frozen') or {}
    catalog_sha = frozen.get('catalog_sha256') or ''
    original = previous.get('request') or {}
    return (
        flow.get('status') == 'ACTIVE' and flow.get('stage') == 'plan'
        and flow.get('plan_phase') == 'catalog' and flow.get('wardrobe_retry', 0) == 0
        and flow.get('job_id') == previous.get('id') and not flow.get('job_ids')
        and flow.get('project_id') == project['id'] == previous.get('project_id')
        and previous.get('kind') == 'plan_catalog' and previous.get('status') == 'FAILED'
        and previous.get('stage') == 'response_format' and not previous.get('published')
        and bool(previous.get('raw')) and previous.get('base_version') == project['version']
        and previous.get('batch_episode_ids') == episodes and original.get('catalog_wardrobe_finalize')
        and not previous.get('catalog_wardrobe_retry_of_job_id')
        and not (original.get('payload') or {}).get('wardrobe_retry_feedback')
        and catalog_sha == (original.get('payload') or {}).get('catalog_sha256')
        and catalog_sha[:24] == flow.get('wardrobe_catalog_sha') and bool(catalog_sha)
    )


def _legacy_issue(message):
    if not isinstance(message, str) or len(message) > 6_000:
        return []
    text = message.removeprefix('响应技术格式不完整，原始输出已保留：')
    if text in _EXACT_ERRORS:
        return [{'code': _EXACT_ERRORS[text]}]
    issues = []
    for part in text.split('；')[:_MAX_ISSUES]:
        for pattern, code in _LEGACY_PATTERNS:
            if match := re.fullmatch(pattern, part):
                row = {'code': code, **match.groupdict()}
                if 'limit' in row:
                    row['limit'] = int(row['limit'])
                    row['quota_scope'] = 'series' if 'person_ref' in row else 'daily'
                issues.append(row)
                break
    return issues


def _identifiers(payload):
    slots = [*payload.get('new_daily_slots', ()), *payload.get('new_event_slots', ())]
    for candidate in (payload.get('lead_candidates') or {}).values():
        slots.extend(candidate.get('extra_slots_if_lead', ()))
    outfits = [*slots, *payload.get('existing_lead_looks', ()), *payload.get('existing_event_looks', ())]
    people = {row['asset_id'] for row in payload.get('lead_characters', ())}
    people.update((payload.get('lead_candidates') or {}).keys())
    people.update(row['person_ref'] for row in payload.get('event_characters', ()))
    people.update(row['person_ref'] for row in slots)
    looks = {row['asset_id'] for row in outfits} | set(payload.get('reserved_asset_ids', ()))
    scenes = {row['scene_ref'] for row in payload.get('event_scene_candidates', ())}
    return people, looks, scenes


def _known(value, choices, pattern=_ID):
    return isinstance(value, str) and bool(pattern.fullmatch(value)) and value in choices


def _receipt_rows(raw):
    if not isinstance(raw, str) or len(raw) > _MAX_RECEIPT_CHARS:
        return {}
    try:
        return decode_response(raw)[0]
    except (ValueError, RecursionError, StopIteration):
        return {}


def _legacy_event_slot_conflicts(payload, obj):
    from .wardrobe_leads import event_slots
    review=obj.get('lead_review')
    promoted={row['person_ref'] for row in review.values()
              if isinstance(row,dict) and isinstance(row.get('person_ref'),str)} if isinstance(review,dict) else set()
    slots=event_slots(payload,promoted)
    by_id = {row['asset_id']: row for row in slots}
    rows = obj.get('new_assets')
    if not isinstance(rows, list):
        return []
    issues = []
    for row in rows[:_MAX_INDEX_ROWS]:
        if not isinstance(row, dict) or not isinstance(row.get('definition'), dict):
            continue
        slot = row['definition'].get('look_slot')
        if not isinstance(slot, str) or not (slot.startswith('SPECIAL_') or slot == 'SOURCE_SCENE'):
            continue
        key = row.get('asset_id')
        person = row.get('parent_asset_id')
        allowed = by_id.get(key) if isinstance(key, str) else None
        if (not allowed or person != allowed['person_ref']
                or slot not in allowed.get('allowed_look_slots', [allowed['look_slot']])):
            issues.append({'code': 'WARDROBE_SLOT', 'asset_id': key, 'person_ref': person})
    return issues


def _bounded_feedback(job, issues):
    people, looks, scenes = _identifiers(job['request']['payload'])
    obj = _receipt_rows(job.get('raw'))
    choices = {'person_ref': people, 'asset_id': looks, 'related_asset_id': looks,
               'conflict_asset_id': looks, 'scene_ref': scenes}
    output = []
    for issue in issues[:_MAX_ISSUES]:
        if not isinstance(issue, dict):
            continue
        code = issue.get('code')
        if not isinstance(code, str) or code not in _ERRORS:
            continue
        item = {'code': code}
        for field, allowed in choices.items():
            value = issue.get(field)
            if _known(value, allowed, _SCENE_REF if field == 'scene_ref' else _ID):
                item[field] = value
        if issue.get('stage') in _STAGES:
            item['stage'] = issue['stage']
        limit = issue.get('limit')
        if type(limit) is int and 0 <= limit <= 100:
            item['limit'] = limit
            note = issue.get('message') or ''
            scope = issue.get('quota_scope') or ('daily' if '日常装已达到' in note else 'series')
            if scope in _QUOTA_MESSAGES:
                item['quota_scope'] = scope
        for field, key in (('new_assets', 'asset_id'), ('assignments', 'person_ref'), ('event_scene_reviews', 'scene_ref')):
            rows = obj.get(field)
            value = issue.get(key)
            if isinstance(value, str) and value and isinstance(rows, list):
                positions = [index for index, row in enumerate(rows[:_MAX_INDEX_ROWS])
                             if isinstance(row, dict) and row.get(key) == value]
                if positions:
                    item[field + '_indexes'] = positions
                    if key == 'person_ref' and item.get('stage'):
                        ref = rows[positions[0]].get(item['stage'])
                        if _known(ref, looks):
                            item.setdefault('asset_id', ref)
        output.append(item)
    return output


def record_failure(job, error):
    if not job.get('raw'):
        return []
    if isinstance(error, CatalogValidationError):
        issues = error.issues
    elif isinstance(error, json.JSONDecodeError):
        issues = [{'code': 'INVALID_JSON'}]
    elif isinstance(error, ValueError):
        issues = _legacy_issue(str(error))
    else:
        return []
    return _bounded_feedback(job, issues)


def feedback(job):
    if 'wardrobe_validation_issues' in job:
        return job['wardrobe_validation_issues']
    details = job.get('catalog_validation') or {}
    error = job.get('error')
    if error == '响应技术格式不完整，原始输出已保留：新增特殊装必须使用预留的本人同类编号和类别。':
        issues = _legacy_event_slot_conflicts(job['request']['payload'], _receipt_rows(job.get('raw')))
        return _bounded_feedback(job, issues or [{'code': 'WARDROBE_SLOT'}])
    return _bounded_feedback(job, details.get('issues') or _legacy_issue(error))


def apply_feedback(request, previous, issues):
    people, looks, scenes = _identifiers(request['payload'])
    obj = _receipt_rows(previous.get('raw'))
    anchors = {}
    for field, key, allowed in (('new_assets', 'asset_id', looks), ('assignments', 'person_ref', people),
                                ('event_scene_reviews', 'scene_ref', scenes)):
        rows = obj.get(field)
        pattern = _SCENE_REF if key == 'scene_ref' else _ID
        if isinstance(rows, list):
            refs = [row[key] for row in rows[:_MAX_INDEX_ROWS] if isinstance(row, dict)
                    and _known(row.get(key), allowed, pattern)]
            if refs:
                anchors[field] = list(dict.fromkeys(refs))
    request['payload']['wardrobe_retry_feedback'] = {
        'issues': [{**issue, 'message': _QUOTA_MESSAGES.get(issue.get('quota_scope'), _ERRORS[issue['code']])}
                   for issue in issues],
        'previous_candidate_ids': anchors,
    }
    request['system'] += (
        '\n本次是同一冻结目录和原稿的单次服装返修。先按 wardrobe_retry_feedback 核对上轮验收失败项；'
        '其中 indexes 为上轮对应数组从零开始的行位置。只纠正列出的规则冲突及其关联引用，'
        '保留其余正确候选的编号、设计、依据和分配。按本轮合同重新交付全部应有的字段和完整候选，'
        '目录将整批复核。previous_candidate_ids 仅用于定位，候选号不能替代原文或本轮预留槽。'
    )
