"""Source-grounded scene identity for newly frozen storyboard jobs only.

The caller supplies the last *native accepted* scene and current approved image
rows.  This module never reads an analysis prelude or changes source blocks.
"""
from __future__ import annotations

import json
import re
from typing import Any

LEGACY_POLICY = 'CONTINUOUS_APPROVED_SCENE_V2'
POLICY = 'CONTINUOUS_APPROVED_SCENE_V3'
SUPPORTED_POLICIES = frozenset((LEGACY_POLICY, POLICY))
KEY = 'storyboard_scene_continuity_policy'
SNAPSHOT = 'storyboard_scene_image_snapshot'
PENDING_IMAGE = 'FIRST_NATIVE_APPROVAL_AFTER_FREEZE_V1'


SCENE_CONFLICT_FIELD = '_same_place_location_evidence_conflict'
SCENE_RESUME_POLICY = 'V3_PINNED_SCENE_EVIDENCE_READER_RESUME_V1'
SCENE_RESUME_EVENT = 'V3_PINNED_SCENE_EVIDENCE_READER_RESUMED_V1'
SCENE_RESUME_ERROR = 'SCENE_SAME_PLACE_LOCATION_ID_CHANGED'


def _scene_digest(value):
    import hashlib
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(',', ':'), allow_nan=False).encode('utf8')).hexdigest()


def scene_resume_candidate(job, exc=None):
    """Only the old, stopped, unsent V3 reader error; not general retryability."""
    if (exc is not None or job.get('job_type') != 'STORYBOARD_EPISODE'
            or job.get('resource_class') != 'LLM' or job.get('status') not in {'FAILED','BLOCKED','NEEDS_USER_ACTION'}
            or job.get('error_type') != 'PERMANENT' or job.get('error_code') != 'PERMANENT'
            or job.get('error_message') != SCENE_RESUME_ERROR
            or type(job.get('attempt')) is not int or job['attempt'] != 1
            or job.get('worker_id') is not None or job.get('lease_expires_at') is not None):
        return False
    try:
        return (enabled(job) and job['payload'][KEY] == POLICY
            and job['payload'].get('storyboard_generation_contract') == 2
            and job['versions'].get('storyboard_generation_contract') == 2)
    except (ValueError, KeyError, TypeError):
        return False


def pending_image(asset_id, epoch):
    return {'asset_id': asset_id, 'image_id': None, 'version': None,
            'binding_policy': PENDING_IMAGE, 'approval_not_before': epoch}


def is_pending(value):
    return (isinstance(value, dict) and value.get('binding_policy') == PENDING_IMAGE
        and value.get('image_id') is None and value.get('version') is None
        and type(value.get('approval_not_before')) in (int, float))


def marker(value):
    if KEY not in value:
        if SNAPSHOT in value:
            raise ValueError('SCENE_SNAPSHOT_WITHOUT_POLICY')
        return False
    if not isinstance(value[KEY], str) or value[KEY] not in SUPPORTED_POLICIES:
        raise ValueError('SCENE_CONTINUITY_POLICY_UNSUPPORTED')
    return True


def enabled(job):
    parts = [job.get('payload', {}), job.get('versions', {})]
    flags = [marker(x) for x in parts]
    if not any(flags):
        return False
    if (not all(flags) or parts[0].get(KEY) != parts[1].get(KEY)
            or parts[0].get(SNAPSHOT) != parts[1].get(SNAPSHOT)):
        raise ValueError('SCENE_FROZEN_POLICY_DIFFERS')
    if not isinstance(parts[0].get(SNAPSHOT), list):
        raise ValueError('SCENE_FROZEN_IMAGES_REQUIRED')
    approved_image_index(parts[0][SNAPSHOT])
    return True


_TIME = re.compile(r'(?:\s|[，,·/|_-])(?:日|夜|晨|黄昏|白天|晚上|清晨|傍晚|day|night|dawn|dusk)\s*$', re.I)
_MOVE = re.compile(r'从(?P<origin>[^，。；\n]{1,24}?)(?:来到|走到|跑到|驶到|走进|进入|到了|到达|至|去往)(?P<dest>[^，。；\n]{1,24})')
_EXIT = re.compile(r'出门|走出(?:房间|屋内|屋子|室内|门外)|离开(?:房间|屋内|屋子|室内)|进入(?:房间|屋内|屋子|室内)|驶入|驶出')

_TITLE_TIME = r'(?:日|夜|晨|晚|黎明|清晨|黄昏|白天|晚上|傍晚)'
_TITLE_SCOPE = r'(?:内/外|外/内|内|外)'
_TITLE_PLACE = r'[^\n：:。！？!?；;，,▲△【】\[\]（）()“”"「」『』]{1,96}?'
_TITLE_PREFIX = re.compile(r'^\d+\s*[-－]\s*\d+\s*[、.．:：]?\s*')
_TITLE_FORMS = (
    re.compile(r'^(?P<place>' + _TITLE_PLACE + r')\s+(?P<time>' + _TITLE_TIME + r')\s+(?P<scope>' + _TITLE_SCOPE + r')$'),
    re.compile(r'^(?P<place>' + _TITLE_PLACE + r')\s+(?P<scope>' + _TITLE_SCOPE + r')\s+(?P<time>' + _TITLE_TIME + r')$'),
    re.compile(r'^(?P<time>' + _TITLE_TIME + r')\s+(?P<scope>' + _TITLE_SCOPE + r')\s+(?P<place>' + _TITLE_PLACE + r')$'),
)
_TITLE_ENGLISH = re.compile(r'^(?P<scope>INT\.|EXT\.|INT/EXT\.|EXT/INT\.|I/E)\s+(?P<place>' + _TITLE_PLACE + r')\s*[-—]\s*(?:DAY|NIGHT|DAWN|DUSK|MORNING|EVENING|CONTINUOUS)$', re.I)
_TITLE_PARTIAL = (
    re.compile(r'^(?P<place>' + _TITLE_PLACE + r')\s+(?P<time>' + _TITLE_TIME + r')$'),
    re.compile(r'^(?P<place>' + _TITLE_PLACE + r')\s+(?P<scope>' + _TITLE_SCOPE + r')$'),
)
_MOTION_ACTOR = r'(?P<actor>[^\n：:。！？!?；;，,▲△“”"「」『』]{0,24}?)'
_MOTION_PLACE = r'[^\n：:。！？!?；;，,▲△“”"「」『』]{1,48}?'
_MOTION_FROM = re.compile(r'^' + _MOTION_ACTOR + r'从(?P<origin>' + _MOTION_PLACE + r')(?:来到|走到|跑到|驶到|走进|进入|到了|到达|至|去往)(?P<dest>' + _MOTION_PLACE + r')[。.]?$')
_MOTION_EXIT_ENTER = re.compile(r'^' + _MOTION_ACTOR + r'(?:走出|离开)(?P<origin>' + _MOTION_PLACE + r')(?:\s*[，,]\s*|然后|并)?(?:来到|走到|跑到|驶到|走进|进入|到达)(?P<dest>' + _MOTION_PLACE + r')[。.]?$')
_MOTION_EXIT_ONLY = re.compile(r'^' + _MOTION_ACTOR + r'(?:出门|走出|离开|进入|驶入|驶出)(?:' + _MOTION_PLACE + r')?[。.]?$')
_MOTION_NON_ACTUAL = re.compile(r'想|打算|准备|计划|梦|回忆|希望|如果|假如|可能|似乎|说|问|提到|没有|并未|并不|未曾|未能|不曾|从未|不会|不再')
_MOTION_NEGATED = re.compile(r'(?:没有|并未|并不|未曾|未能|不曾|从未|不会|不再|不|没|未)\s*$')


def _title_key(place, scope=''):
    place = re.sub(r'\s+', ' ', place).strip()
    if (not place or re.fullmatch(_TITLE_TIME + '|' + _TITLE_SCOPE, place)
            or re.match(r'^(?:第.+集|人物资料|人物设定|角色资料|演员表|人物|角色|出场人物|演员)(?:[:：\s]|$)', place)):
        return ''
    return place + ('（' + scope + '）' if scope else '')


def _same_title_place(left, right):
    """Omitted scope is not a new room; two explicit different scopes are."""
    def parts(value):
        found = re.fullmatch(r'(?P<place>.+)（(?P<scope>' + _TITLE_SCOPE + r')）', value)
        return (found['place'], found['scope']) if found else (value, '')
    a, sa = parts(left); b, sb = parts(right)
    return a == b and (not sa or not sb or sa == sb)


def _prior_title_key(value):
    """Normalize only explicit legacy scope suffixes in the V3 reader."""
    found = re.fullmatch(r'(?P<place>' + _TITLE_PLACE + r')\s+(?P<scope>' + _TITLE_SCOPE + r')', value)
    return _title_key(found['place'], found['scope']) if found else value


def _source_motion(text):
    """Only a complete explicit physical-motion clause, not a quoted/intended one.

    These lexical guards do not classify or remove any original source. An
    unproven intention remains available to the storyboard with its current LOC.
    """
    text = text.strip().lstrip('▲△').strip()
    for form in (_MOTION_FROM, _MOTION_EXIT_ENTER):
        found = form.fullmatch(text)
        if (found and not _MOTION_NON_ACTUAL.search(found['actor'])
                and not _MOTION_NEGATED.search(found['actor']) and not _MOTION_NEGATED.search(found['origin'])):
            return found, False
        if found:
            # A rejected complete transfer is not a shorter actual exit.
            return None, False
    found = _MOTION_EXIT_ONLY.fullmatch(text)
    return None, bool(found and not _MOTION_NON_ACTUAL.search(found['actor'])
                      and not _MOTION_NEGATED.search(found['actor']))


def source_heading_key(block):
    """V3-only full-line source syntax, never model LOCATION evidence alone.

    Read a copied source block without changing its kind, text, IDs or hashes.
    A dialogue, episode title, analysis item or ordinary sentence cannot supply
    this proof, even when its model metadata claims a different location.
    """
    if (not isinstance(block, dict) or block.get('analysis_only') is True
            or block.get('kind') not in ('scene', 'narration', 'unknown', 'state', None, '')):
        return ''
    text = block.get('text')
    if not isinstance(text, str):
        return ''
    text = text.strip()
    if not text or '\n' in text or '\r' in text:
        return ''
    numbered = _TITLE_PREFIX.match(text)
    text = _TITLE_PREFIX.sub('', text, count=1).strip()
    if text.startswith('【') and text.endswith('】') or text.startswith('[') and text.endswith(']'):
        text = text[1:-1].strip()
    for form in _TITLE_FORMS:
        found = form.fullmatch(text)
        if found:
            return _title_key(found['place'], found['scope'])
    if numbered or block.get('kind') == 'scene':
        for form in _TITLE_PARTIAL:
            found = form.fullmatch(text)
            if found:
                return _title_key(found['place'], found.groupdict().get('scope') or '')
    english = _TITLE_ENGLISH.fullmatch(text)
    if english:
        scope = english['scope'].upper()
        scope = '内' if scope == 'INT.' else '外' if scope == 'EXT.' else '内/外'
        return _title_key(english['place'], scope)
    if (numbered or block.get('kind') == 'scene') and re.fullmatch(_TITLE_PLACE, text):
        return _title_key(text)
    return ''


def _list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            return []
        return parsed if isinstance(parsed, list) else []
    return []


def physical_key(value: Any) -> str:
    """Ignore a heading's day/night suffix, never manufacture a place."""
    if not isinstance(value, str):
        return ''
    text = value.strip()
    while _TIME.search(text):
        text = _TIME.sub('', text).strip()
    return text


def approved_image_index(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    result = {}
    for row in rows:
        if not isinstance(row, dict) or row.get('status') != 'APPROVED':
            continue
        aid = row.get('asset_id')
        if not isinstance(aid, str) or not aid.startswith('LOC_'):
            continue
        if aid in result:
            raise ValueError('SCENE_MULTIPLE_APPROVED_IMAGES')
        if not isinstance(row.get('image_id'), str) or not row['image_id'] or type(row.get('version')) is not int:
            raise ValueError('SCENE_APPROVED_IMAGE_IDENTITY_MISSING')
        result[aid] = {'asset_id': aid, 'image_id': row['image_id'], 'version': row['version']}
    return result


def project(blocks: list[dict[str, Any]], episode_id: str,
            assets: list[dict[str, Any]], approved_images: list[dict[str, Any]],
            previous_scene: dict[str, Any] | None = None, approval_epoch=0, *, policy=POLICY) -> tuple[dict[str, list[str]], list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Carry one approved LOC until explicit source evidence changes place.

    previous_scene must come from the final shot of a native accepted predecessor.
    If that proof is unavailable the caller leaves it empty and blocks a claimed
    cross-episode carry; a model-generated end_state alone is insufficient.
    """
    if not isinstance(blocks, list) or not isinstance(episode_id, str) or not episode_id:
        raise ValueError('SCENE_SOURCE_BLOCKS_REQUIRED')
    if policy not in SUPPORTED_POLICIES:
        raise ValueError('SCENE_CONTINUITY_POLICY_UNSUPPORTED')
    strict_titles = policy == POLICY
    from v2_scene_anchor import source_scene_ids

    images = approved_image_index(approved_images)
    by_ref: dict[str, set[str]] = {}
    locked: set[str] = set()
    for asset in assets:
        if not isinstance(asset, dict) or asset.get('asset_type') != 'LOCATION' or asset.get('definition_status') != 'LOCKED':
            continue
        aid = asset.get('asset_id')
        if not isinstance(aid, str) or not aid.startswith('LOC_'):
            continue
        locked.add(aid)
        refs = _list(asset.get('evidence'))
        if not refs:
            definition = asset.get('definition')
            if isinstance(definition, str):
                try:
                    definition = json.loads(definition)
                except ValueError:
                    definition = None
            if isinstance(definition, dict):
                refs = _list(definition.get('evidence'))
        for ref in refs:
            if isinstance(ref, str):
                by_ref.setdefault(ref, set()).add(aid)
    evidence = {f'{episode_id}:{b.get("id")}': sorted(by_ref.get(f'{episode_id}:{b.get("id")}', ()))
                for b in blocks if isinstance(b, dict) and isinstance(b.get('id'), str)}
    ids = source_scene_ids(blocks, episode_id, evidence)
    prior = previous_scene or {}
    active = prior.get('location_asset_id')
    for aid in locked:
        if aid not in images:
            images[aid] = pending_image(aid, approval_epoch)
    if active is not None:
        if active in locked and is_pending(prior.get('approved_image')) and is_pending(images.get(active)):
            images[active] = prior['approved_image']
        if active not in locked or active not in images or prior.get('approved_image') != images[active]:
            raise ValueError('SCENE_PREVIOUS_APPROVED_IMAGE_CHANGED')
    place = physical_key(prior.get('scene_context_key'))
    if strict_titles:
        place = _prior_title_key(place)
    mapping: dict[str, list[str]] = {}
    projected = []
    projected_scene = None
    prior_base = None
    excluded_instances = {f'{episode_id}:{b.get("id")}' for b in blocks if b.get('analysis_only') is True}
    for block, base_scene in zip(blocks, ids):
        item = dict(block)
        if item.get('analysis_only') is True:
            item['_scene_location_instance_key'] = base_scene
            projected.append(item)
            continue
        ref = f'{episode_id}:{item.get("id")}'
        matches = evidence.get(ref, [])
        if len(matches) > 1:
            raise ValueError('SCENE_AMBIGUOUS_LOCATION_EVIDENCE')
        source_place = source_heading_key(item) if strict_titles else physical_key(item.get('scene_context_key'))
        text = item.get('text') if isinstance(item.get('text'), str) else ''
        if not strict_titles and not source_place and item.get('kind') == 'scene':
            from scene_titles import statistic_scene_locations
            names = statistic_scene_locations(item, include_time_first=True)
            source_place = physical_key(names[0]) if len(names) == 1 else ''
        movable = item.get('kind') in ('action', 'narration', 'unknown', 'state', None, '')
        move = _MOVE.search(text) if movable else None
        exit_move = bool(_EXIT.search(text)) if movable else False
        if strict_titles:
            move, exit_move = _source_motion(text) if movable else (None, False)
        # An explicit source place change can leave the new place unbound. It
        # cannot silently borrow the previous room's approved picture.
        changed = bool((source_place and place and source_place != place) or move or exit_move
            or (source_place and not place and item.get('kind') == 'scene' and not active)
            or (item.get('kind') == 'scene' and not source_place and not matches)
            or (item.get('kind') == 'scene' and matches and active and matches[0] != active))
        if strict_titles:
            same_title = bool(source_place and place and _same_title_place(source_place, place))
            if same_title and '（' not in source_place and '（' in place:
                source_place = place
            changed = bool((source_place and (not place or not same_title)) or move or exit_move)
        if changed:
            active = None
        if projected_scene is None:
            projected_scene = f'{episode_id}:opening' if base_scene in excluded_instances else base_scene
        elif changed:
            projected_scene = f'{episode_id}:{item["id"]}'
        scene_id = projected_scene or base_scene
        item['_scene_location_instance_key'] = scene_id
        projected.append(item)
        prior_base = base_scene
        if move:
            place = physical_key(move.group('dest'))
        elif exit_move:
            place = ''
        elif source_place:
            place = source_place
        elif changed:
            place = ''
        item['_logical_scene_context_key'] = place
        if matches:
            if active and active != matches[0] and not changed:
                if not strict_titles:
                    raise ValueError('SCENE_SAME_PLACE_LOCATION_ID_CHANGED')
                conflict = {'policy':'V3_SAME_PHYSICAL_SCENE_PIN_V1','source_ref':ref,
                    'scene_instance_key':scene_id,'retained_location_asset_id':active,
                    'evidence_location_asset_ids':list(matches),'retained_image_pin':dict(images[active]),
                    'source_block_sha256':_scene_digest({key:block.get(key) for key in ('id','kind','text','start','end')}),
                    'source_place_or_move_changed':False,'semantic_verdict':'NOT_GRANTED'}
                item[SCENE_CONFLICT_FIELD] = {**conflict,'diagnostic_sha256':_scene_digest(conflict)}
            else:
                active = matches[0]
        if active:
            mapping[scene_id] = [active]
    versions = {aid: images[values[0]] for aid, values in mapping.items()}
    return mapping, projected, versions


def previous_scene_from_accepted(final_shot: dict[str, Any], end_state: dict[str, Any],
                                 approved_images: list[dict[str, Any]]) -> dict[str, Any]:
    """Caller must first verify native acceptance and final-shot provenance."""
    if not isinstance(final_shot, dict) or not isinstance(end_state, dict):
        raise ValueError('SCENE_ACCEPTED_FINAL_SHOT_REQUIRED')
    visible = final_shot.get('visible_asset_ids')
    locations = [x for x in visible if isinstance(x, str) and x.startswith('LOC_')] if isinstance(visible, list) else []
    if len(locations) > 1:
        raise ValueError('SCENE_ACCEPTED_FINAL_SHOT_AMBIGUOUS')
    index = approved_image_index(approved_images)
    aid = locations[0] if locations else None
    if aid and aid not in index:
        raise ValueError('SCENE_ACCEPTED_APPROVED_IMAGE_MISSING')
    return {'location_asset_id': aid, 'approved_image': index.get(aid),
            'scene_context_key': end_state.get('scene_context_key')}


def validate_approved_versions(bindings: dict[str, list[str]], versions: dict[str, dict[str, Any]],
                               current_images: list[dict[str, Any]]) -> None:
    current = approved_image_index(current_images)
    for scene, ids in bindings.items():
        if len(ids) == 1 and is_pending(versions.get(scene)) and versions[scene].get('asset_id') == ids[0]:
            continue
        if len(ids) != 1 or versions.get(scene) != current.get(ids[0]):
            raise ValueError('SCENE_APPROVED_IMAGE_VERSION_CHANGED')


def request(system, payload, context):
    if not marker(context):
        return system, payload
    from storyboard_scene_location_bindings import source_scene_reference_context
    from storyboard_cursor import blocks_of, position
    start,_=position(context.get('source_cursor',0),blocks_of(context['production_script']))
    interval=context.get('source_interval')
    end=interval['end'] if isinstance(interval,dict) and 'end' in interval else min(len(blocks_of(context['production_script'])),start+context.get('_format_window_width',12))
    refs = source_scene_reference_context(context,end)
    wire = {**payload, KEY: context[KEY], 'previous_accepted_logical_scene': context.get('previous_accepted_scene', {}),
            'scene_location_approved_images': context.get('scene_location_approved_images', {}), **refs}
    source_ids = {row['paragraph_id'] for row in refs.get('source_scene_references',[])}
    diagnostics = [dict(block[SCENE_CONFLICT_FIELD]) for block in context.get('_scene_anchor_blocks',[])
                   if block.get('id') in source_ids and SCENE_CONFLICT_FIELD in block]
    if diagnostics:
        wire['scene_location_pin_diagnostics'] = diagnostics
    rule = ('\nCONTINUOUS APPROVED SCENE V2 overrides older scene instructions: '
        'Use caller source_scene_references scene_instance_key and logical location. Same physical place repeats the same LOC and exact approved image/version in every segment. '
        'Without a source place or move at an episode opening continue previous_accepted_logical_scene. Day/night changes only light/time prose, never the location image. '
        'An explicit source place change or movement permits a scene change. Never infer places from analysis_only or removed subtitles. Unknown places stay unknown. '
        'Every setting shot uses its exact mapped LOC. Only a pure person close_up with a visible LOOK/CHR may omit that image when the AI chooses; logical scene_instance_key remains. '
        'Set scene_image_required=true on a close_up that still requires the setting. A landscape/object close_up is not this exception. '
        'A FIRST_NATIVE_APPROVAL_AFTER_FREEZE_V1 image record is pending approval: still bind its real LOC ID in the storyboard; image approval is a later video preflight requirement, not a reason to stop script generation. '
        'Keep scene_instance_key on shots and ending; do not select a newer or different approved image. Do not invent LOC IDs.\n')
    from storyboard_reference_scope_policy import marker as reference_scope_marker
    if reference_scope_marker(context):
        from storyboard_planned_reference import HASH
        provenance = context.get('planned_reference_provenance')
        if (not isinstance(provenance, dict) or provenance.get('snapshot_sha256') != context.get(HASH)
                or provenance.get('authority') != 'SOURCE_REFERENCE_PLAN_ONLY_NOT_NATIVE_ACCEPTANCE'):
            raise ValueError('PLANNED_REFERENCE_REQUEST_PROVENANCE_REQUIRED')
        wire = {**wire, 'previous_planned_logical_scene': context.get('previous_planned_reference_scene', {}),
            'planned_reference_provenance': provenance,
            'planned_reference_diagnostics': context.get('planned_reference_diagnostics', [])}
        rule = rule.replace('previous_accepted_logical_scene', 'previous_planned_logical_scene')
        rule += ('The previous_planned_logical_scene is a frozen full-source reference plan, not an accepted previous storyboard or semantic PASS. '
            'Use that planned LOC/pin until the source names or moves to another place. '
            'When planned_reference_diagnostics lists ambiguous catalog evidence, choose the current reference in this same normal response; '
            'do not demand a previous episode completion, a separate review, or manual approval. '
            'Action, time, story and shot continuity remain generation instructions, never additional content-review gates.\n')
    if context[KEY] == POLICY:
        rule = rule.replace('CONTINUOUS APPROVED SCENE V2', 'CONTINUOUS APPROVED SCENE V3', 1)
        rule += 'Only a full-line original scene heading or explicit source movement establishes a new place; different model LOCATION evidence alone cannot change the physical scene. Same-place scene_location_pin_diagnostics preserve the caller pinned LOC and original image; they report conflicting catalog evidence, never authorize a move or grant semantic PASS.\n'
    label = 'CONTINUOUS APPROVED SCENE ' + ('V3' if context[KEY] == POLICY else 'V2') + ' overrides older scene instructions'
    from storyboard_scene_transition import request as transition_request
    return transition_request(system if label in system else system+rule,wire,context,end)


def validate_segment(segment, context, end):
    from storyboard_reference_scope_policy import marker as reference_scope_marker
    if reference_scope_marker(context):
        from storyboard_planned_reference import reference_context
        context = reference_context(context, segment)
    if not marker(context):
        return []
    from storyboard_scene_location_bindings import validate_continuous_scene_bindings, source_scene_reference_context
    from storyboard_cursor import fragments, blocks_of
    blocks = blocks_of(context['production_script'])
    consumed = {f['paragraph_id'] for f in fragments(context['source_cursor'], end, blocks)}
    allowed = {b['_scene_location_instance_key'] for b in context['_scene_anchor_blocks']
        if b['id'] in consumed and b.get('analysis_only') is not True}
    errors = validate_continuous_scene_bindings(segment, context['scene_location_bindings'],
        context['scene_location_approved_images'], context[SNAPSHOT])
    from storyboard_scene_transition import derive as transition_context, permits as transition_permits
    transitions=transition_context(context,end)
    by_scene={value['scene_instance_key']:value for value in transitions}
    scoped=[]
    for error in errors:
        transition=by_scene.get(error.get('scene_instance_key'))
        if error.get('code')=='SCENE_CONTINUITY_REFERENCE' and transition is not None:
            index=int(error['path'].split('[',1)[1].split(']',1)[0])
            if transition_permits(transition,segment,index,context):continue
            error['native_scene_transition']=transition
        scoped.append(error)
    errors=scoped
    # Explain the exact source scope and the original position of asset facts.
    # Later-place evidence must not be presented as an event already consumed.
    source_rows=source_scene_reference_context(context,end).get('source_scene_references',[])
    catalog={row.get('asset_id'):row for row in context.get('global_asset_registry',[]) if isinstance(row,dict)}
    for error in errors:
        if error.get('code')!='SCENE_CONTINUITY_REFERENCE':continue
        key=error.get('scene_instance_key')
        error['consumed_source_paragraph_ids']=[row['paragraph_id'] for row in source_rows if row.get('scene_instance_key')==key]
        evidence={}
        for aid in error.get('expected_location_asset_ids',[]):
            asset=catalog.get(aid,{})
            refs=_list(asset.get('evidence'))
            definition=asset.get('definition')
            if isinstance(definition,str):
                try:definition=json.loads(definition)
                except (TypeError,ValueError):definition=None
            if not refs and isinstance(definition,dict):refs=_list(definition.get('evidence'))
            evidence[aid]=[ref for ref in refs if isinstance(ref,str)]
        error['location_original_evidence_ids']=evidence
    shots = segment.get('shots', [])
    for i, shot in enumerate(shots):
        if isinstance(shot, dict) and shot.get('scene_instance_key') not in allowed:
            errors.append({'code': 'SCENE_SOURCE_INSTANCE', 'path': f'shots[{i}].scene_instance_key',
                'message': 'Use a consumed narrative source scene instance', 'allowed_scene_instance_keys': sorted(allowed)})
    if shots and isinstance(shots[-1], dict) and isinstance(segment.get('end_state'), dict):
        if segment['end_state'].get('scene_instance_key') != shots[-1].get('scene_instance_key'):
            errors.append({'code': 'SCENE_END_INSTANCE', 'path': 'end_state.scene_instance_key', 'message': 'Ending logical scene must match final shot'})
    return errors


def bind_segment(segment, context):
    from storyboard_reference_scope_policy import marker as reference_scope_marker
    if reference_scope_marker(context):
        from storyboard_planned_reference import reference_context
        context = reference_context(context, segment)
    if not marker(context) or not isinstance(segment, dict) or not isinstance(segment.get('end_state'), dict):
        return segment
    shots = segment.get('shots')
    if not isinstance(shots, list) or not shots or not isinstance(shots[-1], dict):
        return segment
    scene = shots[-1].get('scene_instance_key')
    ids = context.get('scene_location_bindings', {}).get(scene, [])
    place = next((b.get('_logical_scene_context_key', '') for b in reversed(context.get('_scene_anchor_blocks', []))
        if b.get('_scene_location_instance_key') == scene and b.get('analysis_only') is not True), '')
    logical = {'location_asset_id': ids[0] if ids else None,
        'approved_image': context.get('scene_location_approved_images', {}).get(scene), 'scene_context_key': place}
    versions={key:value for key,value in context.get('scene_location_approved_images',{}).items() if any(isinstance(s,dict) and s.get('scene_instance_key')==key for s in shots)}
    from storyboard_scene_transition import derive as transition_context, permits as transition_permits
    interval=context.get('source_interval')
    transitions=transition_context(context,interval.get('end') if isinstance(interval,dict) else None)
    transition=next((v for v in transitions if v['scene_instance_key']==scene),None)
    actual=[a for a in shots[-1].get('visible_asset_ids',[]) if isinstance(a,str) and a.startswith('LOC_')]
    choice=None
    if transition is not None and len(actual)==1 and transition_permits(transition,segment,len(shots)-1,context) and actual!=ids:
        pin=next((v for v in context.get('scene_location_approved_images',{}).values() if isinstance(v,dict) and v.get('asset_id')==actual[0]),None)
        if pin is None:raise ValueError('SCENE_TRANSITION_ORIGINAL_IMAGE_PIN_REQUIRED')
        logical={**logical,'location_asset_id':actual[0],'approved_image':pin}
        versions={**versions,scene:pin}
        choice={'policy':transition['policy'],'derived_transition_sha256':transition['proof_sha256'],'actual_location_asset_id':actual[0]}
    if transition is not None:
        used_locations={aid for shot in shots if shot.get('scene_instance_key')==scene
                        for aid in shot.get('visible_asset_ids',[]) if isinstance(aid,str) and aid.startswith('LOC_')}
        allowed=set(transition['allowed_existing_location_asset_ids'])
        # One physical transition can use both locations under the immutable
        # source scene key. Preserve each actually bound original native pin;
        # the final destination pin must not hide the earlier origin picture.
        if len(used_locations)>1 and used_locations<=allowed:
            pins={}
            for aid in sorted(used_locations):
                pin=next((v for v in context.get('scene_location_approved_images',{}).values()
                          if isinstance(v,dict) and v.get('asset_id')==aid),None)
                if pin is None:raise ValueError('SCENE_TRANSITION_ORIGINAL_IMAGE_PIN_REQUIRED')
                pins[aid]=pin
                if aid!=logical['location_asset_id']:versions[scene+'::source-transition::'+aid]=pin
            choice={'policy':transition['policy'],'derived_transition_sha256':transition['proof_sha256'],
                    'actual_location_asset_id':logical['location_asset_id'],'actual_location_pins':pins}
    state={**segment['end_state'],KEY:context[KEY],'_logical_scene':logical,'_scene_location_approved_images':versions}
    if reference_scope_marker(context):
        from storyboard_planned_reference import HASH
        state[HASH] = context[HASH]
        state['_planned_reference_provenance'] = dict(context['planned_reference_provenance'])
    state.pop('_scene_transition_choice',None)  # Caller derives this proof; never trust provider metadata.
    if choice is not None:state['_scene_transition_choice']=choice
    return {**segment,'end_state':state}


def resolve_pending_versions(db, project_id, production_version, versions):
    """Resolve the first native approval after the immutable source job epoch.

    asset_events is the native append-only approval history. Selecting the first
    exact event makes this binding stable even before any preflight was saved.
    The current latest approved picture is never used as a replacement policy.
    """
    result = {}
    for key, value in versions.items():
        if not is_pending(value):
            result[key] = value
            continue
        row = db.execute("SELECT e.event_id,e.image_id,e.created_at,i.version,i.asset_id FROM asset_events e "
            "JOIN asset_images i ON i.image_id=e.image_id AND i.project_id=e.project_id "
            "AND i.production_version=e.production_version AND i.asset_id=e.asset_id "
            "WHERE e.project_id=? AND e.production_version=? AND e.asset_id=? AND e.event_type='ASSET_APPROVED' "
            "AND e.created_at>=? ORDER BY e.created_at,e.rowid LIMIT 1",
            (project_id, production_version, value['asset_id'], value['approval_not_before'])).fetchone()
        if row is None:
            raise ValueError('APPROVED_IMAGE_MISSING:'+value['asset_id'])
        result[key] = {'asset_id': row['asset_id'], 'image_id': row['image_id'], 'version': row['version']}
    return result


