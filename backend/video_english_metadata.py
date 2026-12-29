"""Reuse authoritative, exact English translations for video reference metadata.

This module does not translate or infer content. Missing translations remain
unchanged so callers can surface the original rather than lose design details.
"""
import re

def _non_english(value):
    from .video_prompt_language import non_english_letter
    return bool(non_english_letter(value))


_RESERVED = re.compile(r'[<>]|\{\{|\}\}|\b(?:BIND|CHR|LOOK|LOC|PROP|MEM|META|TEXT)_[A-Za-z0-9_]+\b|\b(?:Subject|Picture|Audio)\s*\d+\b', re.I)


def _translated(value, translations):
    if not isinstance(value, str):
        return value
    candidate = translations.get(value)
    if (isinstance(candidate, str) and candidate.strip()
            and not _non_english(candidate) and not _RESERVED.search(candidate)):
        return candidate.strip()
    return value


def apply(wire, translations):
    """Apply exact staged translations to descriptive fields, in place.

    Identity refs, dialogue, visible wording, image ordinals and source data
    are intentionally untouched. The lookup must be the checked mapping from
    the same project, not a guessed or partially matched translation.
    """
    if not isinstance(translations, dict):
        return
    props = wire.get('text_only_props')
    if isinstance(props, dict):
        for ref, value in props.items():
            props[ref] = _translated(value, translations)
    for person in wire.get('text_only_people') or []:
        if isinstance(person, dict) and 'text_description' in person:
            person['text_description'] = _translated(person['text_description'], translations)
    for image in wire.get('image_directory') or []:
        if not isinstance(image, dict):
            continue
        for member in image.get('group_member_descriptions') or []:
            if isinstance(member, dict) and 'description' in member:
                member['description'] = _translated(member['description'], translations)


def style_text(style, translations):
    """Resolve a whole style only from an exact translation or known default."""
    if style == '真人摄影写实 / photorealistic live-action photography':
        return 'photorealistic live-action photography'
    return _translated(style, translations if isinstance(translations, dict) else {})


def candidates(context, projected=None):
    """Collect exact renderable descriptions from the actual reference projection."""
    from . import native
    from .video_reference_binding import definition
    assets = {a.get('asset_id'): a for a in context.get('assets', []) if a.get('asset_id')}
    bindings = context.get('bindings', [])
    found = []
    def add(value):
        if isinstance(value, str) and value.strip() and _non_english(value) and value not in found:
            found.append(value)
    style = (context.get('project_style') or {}).get('text')
    if style != '真人摄影写实 / photorealistic live-action photography': add(style)
    projected = projected or {}
    for value in projected.get('text_people', []): add(value)
    for value in projected.get('text_props', {}).values(): add(value)
    selected = set(projected.get('selected_images', []))
    for b in bindings:
        if b.get('look_ref') not in selected: continue
        look = assets.get(b.get('look_ref'), {})
        d = definition(look)
        group = d.get('group_visual_policy') or definition(assets.get(look.get('parent_asset_id'), {})).get('group_visual_policy') or {}
        members = group.get('members', []) if isinstance(group, dict) else []
        matches = [m for m in members if isinstance(m, dict) and
                   (m.get('character_ref') == b.get('person_ref') or
                    (m.get('member_key') and b.get('person_ref') == 'MEM_' + native.digest([look.get('parent_asset_id'), m['member_key']])[:20]))]
        if len(matches) != 1: continue
        pieces = []
        for key in ('source_constraints', 'appearance'):
            value = matches[0].get(key)
            if isinstance(value, str) and value.strip(): pieces.append(value.strip())
            elif isinstance(value, list): pieces.extend(x.strip() for x in value if isinstance(x, str) and x.strip())
        if pieces: add('; '.join(pieces))
    return {'META_' + str(i + 1): value for i, value in enumerate(found)}


def project_references(project, episode_id, native_request, contexts):
    """Use the same native projector as media; failure remains visible at render."""
    from .snapshot_copy import copy_data
    from .video_reference_binding import (ADAPTIVE_BUDGET_POLICIES, LEGACY_BUDGET_POLICY,
                                          catalog_text_appearance, render_reference_budget)
    from storyboard_v4_wire import build_snapshot
    from storyboard_v47_turns import expand as expand_turns
    from storyboard_v46_wire_projection import expand as expand_bindings
    from storyboard_v42_references import project as project_images
    board = project['storyboards'][episode_id]
    technical = copy_data(board.get('technical') or {})
    snapshot = native_request.get('_reference_snapshot')
    if snapshot is None:
        snapshot = build_snapshot(native_request['context'])
    from . import dialogue_supplement
    if dialogue_supplement.active(project, episode_id):
        dialogue_supplement.update_reference_snapshot(snapshot, native_request['payload'])
    for part in technical.get('segments', []):
        segment = part.get('segment', part)
        for shot in segment.get('shots', []):
            shot.pop('director_plan', None)
            shot['video_direction'] = ''
            for line in shot.get('dialogue', []):
                for key in ('voice_stage', 'voice_gender', 'voice_evidence_ref', 'addressee_ref'): line.pop(key, None)
        segment['video_prompt_fields'] = {'summary':'', 'retention_analysis':'', 'overall_soundscape':'', 'non_diegetic_music':'N/A'}
    ordered = any('start' not in line and 'end' not in line for part in technical.get('segments', [])
                  for shot in part.get('segment', part).get('shots', []) for line in shot.get('dialogue', []))
    expanded, turns = expand_turns(technical, snapshot['turn_ledger'], ordered_speech=ordered)
    expanded, _ = expand_bindings(expanded, snapshot['binding_directory'])
    rows = {r.get('segment_id') or 'SEG%04d' % (i+1): i for i,r in enumerate(technical.get('segments', []))}
    catalog = {a.get('asset_id'): a for a in project.get('assets', []) if a.get('asset_id')}
    out = {}
    for context in contexts:
        sid = context['segment_id']; i = rows[sid]
        budget, _ = render_reference_budget(
            context['plan'], context['bindings'], catalog, context.get('dialogue', []),
            adaptive=board.get('reference_budget_policy') in ADAPTIVE_BUDGET_POLICIES,
            limit=snapshot['wire']['image_reference_limit'],
            policy=board.get('reference_budget_policy',LEGACY_BUDGET_POLICY))
        try:
            selected, maps = project_images({**expanded, 'segments':[expanded['segments'][i]]}, snapshot,
                turn_projection={'segments':[turns['segments'][i]]},
                required_images_by_segment={0:budget['required']}, describe_locked_look=catalog_text_appearance,
                excluded_images_by_segment={0:set(budget['text_props']) | set(budget['support_looks'])})
        except ValueError as exc:
            if getattr(exc,'code',None)!='R42_REQUIRED_REFERENCE_CAPACITY':
                raise
            continue
        master = {r['text_ref']:r for r in selected['text_only_people']}; master.update(snapshot['locked'])
        chosen = maps[0]
        out[sid] = {'selected_images':chosen['selected_image_union'], 'text_props':budget['text_props'],
                    'text_people':[master[key]['text_description'] for key in chosen['text_only_person_refs']]}
    return out


def validate_candidates(issued, returned):
    """Require one nonempty English value per issued ID; return exact mapping."""
    if not isinstance(returned, dict) or set(returned) != set(issued):
        raise ValueError('英文参考描述编号不完整或不匹配')
    result = {}
    for key, source in issued.items():
        value = returned[key]
        if not isinstance(value, str) or not value.strip() or _non_english(value) or _RESERVED.search(value):
            raise ValueError('英文参考描述无效：' + key)
        result[source] = value.strip()
    return result


_SHOT_SCALE = {'远景':'long shot', '大远景':'extreme long shot', '全景':'full shot',
               '中景':'medium shot', '中近景':'medium close shot', '近景':'close shot',
               '特写':'close-up', '大特写':'extreme close-up'}


def framing(value):
    """Translate only an exact known scale; preserve unknown custom text."""
    return _SHOT_SCALE.get(value, value) if isinstance(value, str) else value
