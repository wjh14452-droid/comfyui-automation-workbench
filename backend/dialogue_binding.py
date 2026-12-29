"""Source ownership shared by the shot compiler, reference planner and H3 renderer.

A speaker's identity, a visible Subject, a voice tag and a file ordinal are
separate namespaces. Neither image order nor a listener selects a speaker.
"""

import re
from copy import deepcopy


_PHOTO_ONLY = re.compile(
    r'(?:仅|只)(?:在|于|出现于|出现在|见于|存在于|作为|以)[^，。；\n]{0,18}(?:照片|老相片|合照|合影|相片|画像)'
    r'|(?:照片|老相片|合照|合影|相片|画像)(?:上|中|内|里)?(?:的)?(?:静态人物|静态形象|影像人物)'
    r'|\b(?:only (?:in|on)|seen only in|appears only in) (?:[a-z]+ ){0,4}(?:photo(?:graph)?|portrait)\b', re.I)


def visible_unison(members, visible, listener):
    """One source-confirmed collective turn, with one portrait per actual member."""
    return (isinstance(members,(tuple,list)) and len(members)>=2
            and all(isinstance(person,str) and visible.count(person)==1 for person in members)
            and len(set(members))==len(members) and listener not in members)


def live_speaker_over_photo(scene, line, matches, people, reviewed):
    """A still-picture appearance cannot claim a same-name live actor's spoken line."""
    if (len(matches) < 2 or line.get('voice_mode') != 'spoken' or line.get('ambiguous_visual')
            or line.get('ambiguous_os') or scene.get('time_layer') != 'PRESENT'
            or len(reviewed) > 1 or any(r.get('resolution') != 'visual_person' for r in reviewed)):
        return None
    from .presence import presence_type
    from .catalog_scope_evidence import contextual_role
    if contextual_role(line.get('speaker') or ''):
        return None
    pictured, live = set(), set()
    for p in scene.get('people', []):
        ref = p.get('person_ref')
        if ref not in matches or presence_type(p) == 'mentioned':
            continue
        if presence_type(p) != 'visible' or people.get(ref, {}).get('member_key'):
            return None
        rule = p.get('presence_rule') or ''
        if _PHOTO_ONLY.search(rule):
            pictured.add(ref)
        else:
            live.add(ref)
    if not pictured or len(live) != 1:
        return None
    if reviewed and not set(reviewed[0].get('asset_ids') or ()).issubset(pictured):
        return None
    return next(iter(live))


def owner(line):
    return line.get('_resolved_speaker_ref') or line.get('speaker_ref')


def turn_owner(turn, part):
    """Use the locked identity except for an issued recording choice."""
    if not turn:
        return owner(part) or part.get('speaker_choice')
    choice = part.get('speaker_choice')
    if (isinstance(choice, str) and choice and turn.get('ambiguous_visual') is True
            and part.get('delivery') != 'visual_only'
            and ('allowed_speaker_choices' not in turn or choice in (turn['allowed_speaker_choices'] or ()))):
        return choice
    return owner(turn) or owner(part)


def speaker_numbers(lines):
    return {ref: n for n, ref in enumerate(dict.fromkeys(
        owner(line) for line in lines if line.get('delivery') != 'visual_only' and owner(line)), 1)}


def clean_part(turn, part):
    """Repair redundant fields in a render copy. Keep source offsets and delivery."""
    if not turn:
        return part
    speaker = turn_owner(turn, part)
    edits = {key: turn[key] for key in ('speaker', 'voice_mode', 'source_paragraph_id')
             if key in turn and key in part and part[key] != turn[key]}
    choice = part.get('speaker_choice')
    if choice is not None and (choice != speaker or turn.get('ambiguous_visual') is not True
            or part.get('delivery') == 'visual_only'
            or ('allowed_speaker_choices' in turn and choice not in (turn['allowed_speaker_choices'] or ()))):
        edits['speaker_choice'] = None
    stale = 'speaker_ref' in part and speaker and part['speaker_ref'] != speaker
    if stale:
        edits['speaker_ref'] = speaker
    if not edits and '_resolved_speaker_ref' not in part:
        return part
    result = {**part, **edits}
    result.pop('_resolved_speaker_ref', None)
    if stale or 'speaker_choice' in edits or part.get('_resolved_speaker_ref') not in (None, speaker):
        for key in _VOICE_FIELDS:
            result.pop(key, None)
    return result


_VOICE_FIELDS = ('voice_identity', 'voice_stage', 'voice_gender', 'voice_evidence_ref')


def photo_redirects(scenes, turns):
    """Find stale visual-only catalog decisions contradicted by a resolved live turn."""
    live = {t.get('source_paragraph_id'): t for t in turns.values()
            if t.get('voice_mode') == 'spoken' and not (t.get('ambiguous_visual') or t.get('ambiguous_os'))}
    fixes = {}
    for scene in scenes:
        if scene.get('time_layer') != 'PRESENT' or not scene.get('catalog_review_bindings'):
            continue
        photo = {p['person_ref'] for p in scene.get('people', []) if _PHOTO_ONLY.search(p.get('presence_rule') or '')}
        if not photo:
            continue
        for record in scene['catalog_review_bindings']:
            old = set(record.get('asset_ids') or ())
            if record.get('resolution') != 'visual_person' or len(old) != 1 or not old <= photo:
                continue
            for pid in record.get('source_paragraph_ids', []):
                turn = live.get(pid)
                if (turn and turn.get('turn_ref') and turn.get('speaker_ref') and turn['speaker_ref'] not in photo
                        and any(p.get('person_ref') == turn['speaker_ref'] and p.get('presence_type') == 'visible'
                                for p in scene.get('people', ()))
                        and turn.get('speaker') == record.get('source_name')):
                    fixes[turn['turn_ref']] = next(iter(old))
    return fixes


def legacy_photo_context(context, scenes, result):
    """Reconstruct only a provably identical visual expansion, never the old audio."""
    turns = {t.get('turn_ref'): t for t in context.get('dialogue') or []}
    redirects = photo_redirects(scenes, turns)
    if not redirects or not result:
        return None
    # The authored image directions must not encode the former speaker or
    # force silent/recorded speech. All other input is checked by the full hash.
    text = str(result)
    if (any(ref in text for ref in redirects.values()) or
            re.search(r'\b(?:voice[ -]?over|off[ -]?(?:screen|camera) (?:voice|speaker|speech|dialogue)|'
                      r'(?:speaks?|says?|heard) (?:from )?off[ -]?(?:screen|camera)|silent(?:ly)?|'
                      r'(?:mouth|lips) (?:stay |remain )?(?:closed|shut))\b|画外音|闭口|闭嘴', text, re.I)):
        return None
    return {**context, 'dialogue': [
        {**t, 'speaker_ref': redirects[t['turn_ref']]} if t.get('turn_ref') in redirects else t
        for t in context['dialogue']]}


def render_segment(segment, turns, bindings=None, photo_fixes=()):
    """Only allocate a new branch for historical duplicates that disagree."""
    changed = {}
    for i, shot in enumerate(segment.get('shots', ())):
        rows = shot.get('dialogue') or ()
        projected = []
        for p in rows:
            key = p.get('turn_ref')
            turn = turns.get(key)
            part = clean_part(turn, p)
            if turn and key in photo_fixes and turn.get('voice_mode') == 'spoken':
                part = {k: v for k, v in part.items() if k not in _VOICE_FIELDS}
                count = sum((bindings or {}).get(v.get('binding_ref'), {}).get('person_ref') == owner(turn)
                            for v in shot.get('visible_characters', ()))
                if count == 1 and part.get('delivery') in ('off_screen', 'offscreen'):
                    part['delivery'] = 'source'
            projected.append(part)
        if any(a is not b for a, b in zip(projected, rows)):
            changed[i] = {**shot, 'dialogue': projected}
    if not changed:
        return segment
    return {**segment, 'shots': [changed.get(i, shot) for i, shot in enumerate(segment['shots'])]}


def materialize(turn, part, text, start, end):
    part = clean_part(turn, part)
    speaker = turn_owner(turn, part)
    merged = {**deepcopy(turn), **deepcopy(part), 'text': text[start:end],
              '_continues_after': end < len(text)}
    merged.pop('audible_seconds_floor', None)
    if speaker:
        merged['speaker_ref'] = speaker
    if turn.get('ambiguous_visual') or speaker != turn.get('speaker_ref'):
        for key in _VOICE_FIELDS:
            if key not in part:
                merged.pop(key, None)
    return merged

