"""Register a reusable in-world display for a story's system mechanic."""
import re

from .missing_look import definition
from .vendor.core.source_display_roles import DEVICE_LABEL, panel_line

ENTITY_KIND = 'SYSTEM_SCREEN'
ASSET_RULE = (
    '确认稿明确写出系统文的剧情系统时，为同一个系统规划一套可复用的悬浮屏幕PROP，'
    'definition.entity_kind填写SYSTEM_SCREEN，independent_image_required填写true。'
    '通用系统的source_name填写“系统”，有明确独立名称的不同系统分别保留原名。先用已有编号，同一系统不按集数、任务、奖励或弹窗状态另建。'
    '原稿指定的外观照用，未指定时设计一块带留白的简洁悬浮屏幕。各场提示文案、状态与原播报分别保留原文。'
    '系统声源沿用原稿，屏幕归道具；确有具象化身另按原稿规划。普通软件界面和设备播报本身不触发系统屏幕规则。'
)
SCENE_RULE = (
    '系统屏幕是剧情内的道具。原稿本场明确显示屏幕、悬浮面板或系统光字时使用其PROP编号，'
    '保留本场原文中的显示内容；只有系统播报、未显示画面时保留声源与对白，屏幕不进入本场prop_refs。'
)
IMAGE_RULE = (
    'Show one complete face-on floating in-world display with a blank central area. '
    'Preserve the locked outline, colours and materials. Isolate the display, with a transparent background when supported. '
    'Leave the panel blank for scene-specific lettering. No words, glyphs, icons, subtitles, or scene background. '
    'Final reference image 16:9, with the entire screen within the frame.'
)

_GENERIC_NAMES = {
    '系统', '悬浮系统屏幕', '系统屏幕', '系统面板', '系统界面', '系统光幕', '系统光字', '系统浮窗', '系统弹窗',
    'system', 'system screen', 'floating system screen', 'system panel', 'system interface', 'system display',
}
_EXPLICIT_SCREEN = re.compile(
    r'(?:悬浮|全息)(?:的)?系统(?:屏幕|面板|界面|光幕)|'
    r'\b(?:floating|holographic) system (?:panel|screen|display)\b', re.I,
)
_PANEL_APPEARS = re.compile(
    r'(?<!电脑)(?<!手机)(?<!操作)(?<!门禁)(?<!监控)系统(?:面板|光幕|光字|屏幕|界面)(?:在)?(?:悬浮|浮现|浮出|弹出|显现|飘浮)|'
    r'(?:眼前|面前|半空|空中|视野).{0,15}(?:展开|弹出|浮出|浮现).{0,14}系统(?:面板|光幕|屏幕|界面)')
_PANEL_IN_USE = re.compile(
    r'(?:盯着|看向|望向|指向|查看|打开|点开|点击|触碰|轻触|唤出|调出|关掉|关闭)(?:了)?(?:眼前的|面前的)?系统(?:面板|光幕|屏幕|界面)')
_SETTING = re.compile(
    r'系统文|系统流|系统金手指|(?:重生|穿书|攻略|修仙|末日生存)系统|'
    r'\b(?:litrpg|cultivation system|quest system)\b', re.I,
)
_SPEAKER = re.compile(
    r'(?:系统(?:提示音?|播报)?|system(?: (?:voice|announcement|notification))?)'
    r'(?:\s*[（(]?(?:v\.?o\.?|o\.?s\.?|画外音|画外声)[）)]?)?', re.I,
)
_MECHANIC = re.compile(
    r'宿主|新手任务|任务奖励|签到奖励|系统商城|属性点|技能点|'
    r'\b(?:host detected|new quest|quest reward|skill unlocked|stat points)\b', re.I,
)
_FLOATING = re.compile(
    r'(?:眼前|面前|半空|空中|视野).{0,22}(?:浮出|浮现|弹出|展开|显现).{0,22}'
    r'(?:光字|光幕|光屏|屏幕|界面|面板|窗口)|'
    r'(?:浮现|浮出|弹出).{0,14}系统(?:面板|屏幕|界面|光幕)|'
    r'\b(?:floating|holographic)\b.{0,28}\b(?:screen|panel|display|text)\b', re.I,
)


def is_system_screen(asset):
    return (asset.get('asset_type') == 'PROP' and definition(asset).get('entity_kind') == ENTITY_KIND
            and asset.get('definition_status') not in ('IDENTITY_ALIAS', 'RETAINED_DESIGN'))


def panel_visible(text):
    return bool(_EXPLICIT_SCREEN.search(text) or _PANEL_APPEARS.search(text) or panel_line(text))


def _evidence(sources):
    """Only anchor rule-based additions in explicit setting or paired visual and voice evidence."""
    from source_voice_syntax_v4 import DEVICE_VOICE, block_voice_source

    by_episode = {}
    visible_by_episode = {}
    device_refs = set()
    for source in sources:
        blocks = [b for b in source['draft']['blocks'] if b.get('kind') != 'blank']
        refs = set()
        visible = set()
        panel_interactions = set()
        for index, block in enumerate(blocks):
            if not block.get('id') or block.get('uncertain') or block.get('analysis_only'):
                continue
            contents = block.get('text') or ''
            if block.get('kind') in ('action', 'narration', 'context'):
                explicit = panel_visible(contents)
                if _SETTING.search(contents) or explicit:
                    refs.add(block['id'])
                if block.get('kind') in ('action', 'narration'):
                    if explicit:
                        visible.add(block['id'])
                    elif _PANEL_IN_USE.search(contents):
                        panel_interactions.add(block['id'])
            if block_voice_source(block) != DEVICE_VOICE:
                continue
            # Separate device speech from the narrower evidence for a story
            # system. A door scanner's announcement never creates a panel.
            device_refs.add(f"{source['episode_id']}:{block['id']}")
            if not _SPEAKER.fullmatch((block.get('speaker') or '').strip()):
                continue
            if _MECHANIC.search(contents):
                refs.add(block['id'])
            for neighbor in blocks[max(0, index - 1):index + 2]:
                if (neighbor.get('kind') in ('action', 'narration') and neighbor.get('id')
                        and not (neighbor.get('uncertain') or neighbor.get('analysis_only'))
                        and _FLOATING.search(neighbor.get('text') or '')):
                    refs.update((neighbor['id'], block['id']))
                    visible.add(neighbor['id'])
        if refs:
            refs.update(panel_interactions)
            visible.update(panel_interactions)
            eid = source['episode_id']
            by_episode[eid] = [f"{eid}:{b['id']}" for b in blocks if b.get('id') in refs]
            if visible:
                visible_by_episode[eid] = visible
    return by_episode, visible_by_episode, device_refs


def _key(asset, grounded):
    source_name = definition(asset).get('source_name')
    source_name = source_name.strip().casefold() if isinstance(source_name, str) else ''
    if is_system_screen(asset):
        return source_name if source_name and source_name not in _GENERIC_NAMES else '系统'
    if (grounded and asset.get('asset_type') == 'PROP'
            and asset.get('definition_status') not in ('IDENTITY_ALIAS', 'RETAINED_DESIGN')
            and (asset.get('name') or '').strip().casefold() in _GENERIC_NAMES
            and source_name in _GENERIC_NAMES | {''}):
        return '系统'
    return None


def register(catalog, prior_ids, sources):
    """Keep the frozen ID and exact source spans when a batch discovers the same system."""
    by_episode, _, device_refs = _evidence(sources)
    audit = []
    if device_refs:
        # A model sometimes builds a person and costume from the speaker label.
        # Keep any frozen identity or a new avatar with its own source evidence.
        from .source_evidence_refs import expanded_refs, source_block_index
        index = source_block_index(sources)
        voices = set()
        for asset in catalog:
            if (asset['asset_id'] in prior_ids or asset.get('asset_type') != 'CHARACTER'
                    or not (_SPEAKER.fullmatch((asset.get('name') or '').strip())
                            or DEVICE_LABEL.fullmatch((asset.get('name') or '').strip()))):
                continue
            refs = list(asset.get('evidence') or [])
            refs.extend((definition(asset).get('usage_rules') or {}).get('evidence_paragraph_ids') or [])
            covered = set(expanded_refs(refs, index))
            if covered and covered <= device_refs:
                voices.add(asset['asset_id'])
        if voices:
            removed = [asset['asset_id'] for asset in catalog if asset['asset_id'] in voices
                       or (asset.get('asset_type') == 'LOOK' and asset.get('parent_asset_id') in voices)]
            audit.extend({'code': 'drop_system_voice_from_cast', 'asset_id': aid} for aid in removed)
            removed = set(removed)
            catalog[:] = [asset for asset in catalog if asset['asset_id'] not in removed]

    groups = {}
    for asset in catalog:
        key = _key(asset, bool(by_episode))
        if key is not None:
            groups.setdefault(key, []).append(asset)

    removed = set()
    if by_episode and not groups:
        occupied = {asset['asset_id'] for asset in catalog}
        base = aid = 'PROP_SYSTEM_SCREEN'
        number = 2
        while aid in occupied:
            aid = f'{base}_{number}'
            number += 1
        new = {
            'asset_id': aid, 'asset_type': 'PROP', 'name': '悬浮系统屏幕', 'scope': 'GLOBAL',
            'parent_asset_id': None, 'definition_status': 'LOCKED',
            'description': '用于显示原稿系统提示的悬浮屏幕。默认冷白冰蓝、细边框，屏内留白。',
            'definition': {'source_name': '系统', 'description_origin': 'design_suggestion'},
            'evidence': [],
        }
        catalog.append(new)
        groups['系统'] = [new]
        audit.append({'code': 'register_system_screen', 'asset_id': aid})

    for key, candidates in groups.items():
        chosen = next((a for a in candidates if a['asset_id'] in prior_ids), candidates[0])
        definition_values = dict(definition(chosen))
        usage = dict(definition_values.get('usage_rules') or {})
        notes = {'evidence': list(chosen.get('evidence') or [])}
        for field in ('episode_ids', 'evidence_paragraph_ids', 'phases'):
            notes[field] = list(usage.get(field) or [])
        if key == '系统':
            refs = [ref for episode_refs in by_episode.values() for ref in episode_refs]
            notes['episode_ids'].extend(by_episode)
            notes['evidence'].extend(refs)
            notes['evidence_paragraph_ids'].extend(refs)
        for asset in candidates:
            aid = asset['asset_id']
            if asset is chosen or aid in prior_ids:
                continue
            removed.add(aid)
            audit.append({'code': 'reuse_system_screen', 'original': aid, 'canonical': chosen['asset_id']})
            notes['evidence'].extend(asset.get('evidence') or [])
            scope = definition(asset).get('usage_rules') or {}
            for field in ('episode_ids', 'evidence_paragraph_ids', 'phases'):
                notes[field].extend(scope.get(field) or [])
        chosen['evidence'] = list(dict.fromkeys(notes.pop('evidence')))
        for field, values in notes.items():
            if values:
                usage[field] = list(dict.fromkeys(values))
        definition_values.update(entity_kind=ENTITY_KIND, independent_image_required=True, usage_rules=usage)
        chosen['definition'] = definition_values
    if removed:
        catalog[:] = [asset for asset in catalog if asset['asset_id'] not in removed]
    return audit


def bind_visible_screen(relationships, catalog, sources, eligible_ids, scene_scope):
    """Fill a missing reference only when an explicit screen cue names one reusable asset."""
    candidates = [a['asset_id'] for a in catalog if is_system_screen(a) and a['asset_id'] in eligible_ids]
    if len(candidates) != 1:
        return []
    aid = candidates[0]
    _, visible, _ = _evidence(sources)
    audit = []
    for eid, entry in relationships['episodes'].items():
        if eid not in visible:
            continue
        for scene in entry['scenes']:
            sid = scene['scene_id']
            if eid in scene_scope and sid not in scene_scope[eid]:
                continue
            refs = scene['prop_refs']
            ids = visible[eid].intersection(scene['source_paragraph_ids'])
            if ids and aid not in refs:
                refs.append(aid)
                audit.append({'code': 'bind_visible_system_screen', 'episode_id': eid, 'scene_id': sid,
                              'asset_id': aid, 'source_evidence_ids': sorted(ids)})
    return audit
