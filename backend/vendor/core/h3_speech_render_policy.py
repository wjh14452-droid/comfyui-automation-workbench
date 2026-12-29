"""New native speech rendering; image ordinals never allocate voice identities.

Pure local projection. Original provider responses and historical prompts are
never edited. The native frozen job/input policy authorizes this version only.
"""
from copy import deepcopy
import hashlib
import html
import json
import re

KEY = 'h3_speech_render_policy'
POLICY = 'FIRST_AUDIBLE_SPEAKER_PLAIN_LANGUAGE_D_V1'
ROSTER = 'h3_speech_speaker_roster'
_TAG = re.compile(r'<d(?=\s|>)(?P<attrs>(?:[^<>"\']|"[^"<>]*"|\'[^\'<>]*\')*)>(?P<body>.*?)</d>', re.S)


def marker(value):
    if KEY in value and value[KEY] != POLICY:
        raise ValueError('Unsupported frozen H3 speech rendering policy')
    return value.get(KEY) == POLICY


def check_job(job, context=None):
    parts = (job.get('payload', {}), job.get('versions', {}))
    present = any(KEY in part for part in parts)
    if not present:
        if context is not None and KEY in context:
            raise ValueError('Old task cannot gain H3 speech rendering policy')
        return False
    if not all(marker(part) for part in parts):
        raise ValueError('H3 speech policy requires both frozen job fields')
    if job.get('job_type') not in ('STORYBOARD_EPISODE', 'STORYBOARD_QUALITY'):
        raise ValueError('H3 speech policy requires its native storyboard owner')
    if context is not None and not marker(context):
        raise ValueError('H3 speech stage lost its frozen policy')
    return True


def enabled(segment):
    state = segment.get('end_state') or {}
    if isinstance(state, str):
        state = json.loads(state)
    return marker(state)


def _ordered_lines(lines,segment):
    from storyboard_reference_scope_policy import segment_enabled
    if segment_enabled(segment):return enumerate(lines)
    return sorted(enumerate(lines),key=lambda item:(item[1]['start'],item[0]))


def _lines(segment):
    from video_dialogue_integrity import lines
    return lines(segment)


def language(line, segment):
    text = line['text']
    if re.search(r'[\u3400-\u9fff\uf900-\ufaff]', text):
        return 'Chinese'
    if re.search(r'[A-Za-z]', text):
        return 'English'
    from v2_shot_prompt import dialogue_language
    return segment.get('end_state',{}).get('_h3_speech_language') or dialogue_language(segment)


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def _validate_rows(rows):
    if not isinstance(rows,list):raise ValueError('H3 speaker roster must be an array')
    for row in rows:
        if (not isinstance(row,dict) or set(row)!={'key','number','character_id','names','asset_ids','owned_look_ids'}
                or type(row.get('number')) is not int or row['number']<1
                or not isinstance(row.get('key'),str) or not row['key']
                or row.get('character_id') is not None and not isinstance(row['character_id'],str)
                or not isinstance(row.get('names'),list) or not row['names']
                or not all(isinstance(name,str) and name for name in row['names'])
                or not isinstance(row.get('asset_ids'),list)
                or not all(isinstance(asset,str) and asset for asset in row['asset_ids'])
                or not isinstance(row.get('owned_look_ids'),list)
                or not all(isinstance(asset,str) and asset for asset in row['owned_look_ids'])):
            raise ValueError('Malformed frozen H3 speaker roster entry')


def roster(segment):
    if not enabled(segment):
        return []
    rows = segment['end_state'].get(ROSTER)
    if not isinstance(rows, list):
        raise ValueError('New H3 speech policy lacks its frozen speaker roster')
    _validate_rows(rows)
    if [row.get('number') for row in rows] != list(range(1, len(rows) + 1)):
        raise ValueError('H3 speaker numbers are not consecutive first-speaking identities')
    actual = _lines(segment)
    first = {}
    for index, line in _ordered_lines(actual,segment):
        entry = speaker(segment, line, rows=rows)
        first.setdefault(entry['number'], len(first) + 1)
    if any(number != order for number, order in first.items()) or len(first) != len(rows):
        raise ValueError('H3 speaker roster differs from actual first audible order')
    return rows


def speaker(segment, line, *, rows=None):
    rows = segment['end_state'].get(ROSTER) if rows is None else rows
    if not isinstance(rows, list):
        raise ValueError('H3 speaker roster missing')
    _validate_rows(rows)
    asset = line.get('speaker_asset_id')
    matched = [row for row in rows if (asset in row['asset_ids'] if asset else
               not row['asset_ids'] and line['speaker'] in row['names'])
               and (not row['key'].startswith('group_member:') or line['speaker'] in row['names'])]
    if len(matched) != 1:
        raise ValueError('Speech has no unique exact frozen voice owner')
    return matched[0]


def identity(segment, line, resolved=None):
    entry = speaker(segment, line)
    positions = {row['asset_id']: i for i, row in enumerate(resolved or [], 1)}
    asset = line.get('speaker_asset_id')
    number = positions.get(asset)
    if number is None and entry['character_id']:
        shot_number=line.get('shot')
        shots=segment.get('shots') or []
        visible=set(shots[shot_number-1].get('visible_asset_ids',[])) if isinstance(shot_number,int) and 0<shot_number<=len(shots) else set()
        matches=[row['asset_id'] for row in resolved or [] if row.get('parent_asset_id')==entry['character_id'] and (not visible or row['asset_id'] in visible)]
        if len(matches)==1:number=positions[matches[0]]
    if number is not None:
        who = f'<Subject {number}>'
    elif entry['character_id']:
        from storyboard_reference_overflow import speech_identity
        who = speech_identity(segment,line) or asset or entry['character_id']
    elif line['speaker'].strip().casefold() in {'旁白', '画外音', 'narrator', 'narration', 'voiceover', 'voice-over'}:
        who = 'The off-screen narrator'
    else:
        who = f"The off-screen voice identified as Voice {entry['number']}"
    if entry['key'].startswith('group_member:'):
        who += ' member identified in the source as ' + line['speaker']
    return f"{who} (S{entry['number']})"


def render_line(segment, line, resolved=None):
    owner = identity(segment, line, resolved)
    from storyboard_reference_scope_policy import segment_enabled
    timing = ('' if segment_enabled(segment) else f"From {line['start']:g} to {line['end']:g} seconds, ")
    mode = line['voice_mode']
    if mode == 'spoken':
        delivery = f'{owner} says with natural synchronized lip movement'
        after = 'All other visible people keep their mouths closed.'
    elif mode == 'off_screen':
        delivery = f'{owner} speaks from outside the frame'
        after = 'All visible people keep their mouths closed during this speech.'
    else:
        qualifier = "The inner voice of " if mode == 'internal' else ''
        delivery = f'{qualifier}{owner} says in an off-screen voiceover'
        after = 'If the speaker is visible, their lips remain closed. All other visible people keep their mouths closed during this voiceover.'
    return (timing + delivery + ': <d>[' + language(line, segment) + '] '
            + html.escape(line['text'], quote=False) + '</d> ' + after)


def decode_body(body, line, segment):
    """Only the exact expected language prefix is metadata; literal text survives."""
    decoded = html.unescape(body)
    expected = '[' + language(line, segment) + '] '
    if decoded.startswith(expected) and decoded[len(expected):] == line['text']:
        return line['text']
    # Raw API text may omit the prefix before the caller's local projection.
    if decoded == line['text']:
        return line['text']
    raise ValueError('H3 tagged language or exact audible words differ')


def project_prompt(segment, prompt, resolved=None):
    from storyboard_reference_scope_policy import segment_enabled
    if segment_enabled(segment):return prompt
    """Convert speech spans only; preserve all original non-speech directions."""
    if not enabled(segment):
        return prompt
    roster(segment)
    from v2_h3_prompt_envelope import parse_envelope, format_envelope
    fields = parse_envelope(prompt)
    if fields is None:
        raise ValueError('New H3 speech rendering requires six fields')
    detail = fields['detailed_description']
    matches = list(_TAG.finditer(detail))
    speech = _lines(segment)
    if len(matches) != len(speech) or len(re.findall(r'</?d(?=\s|>|/|$)', detail)) != 2 * len(matches):
        raise ValueError('Exact structured dialogue tags required for local H3 rendering')
    replacements = []
    for match, line in zip(matches, speech):
        decode_body(match['body'], line, segment)
        if match['attrs'].strip():
            from storyboard_dialogue_tag_compat import _attributes, _decimal
            attrs = _attributes(match['attrs'])
            for key in ('speaker', 'speaker_asset_id', 'voice_mode'):
                if key in attrs and attrs[key] != line.get(key):
                    raise ValueError('Dialogue attribute conflicts with its actual owner')
            for key in ('start', 'end', 'shot'):
                if key in attrs and _decimal(attrs[key]) != _decimal(line[key]):
                    raise ValueError('Dialogue attribute conflicts with its actual timeline')
            if 'time' in attrs:
                times = re.fullmatch(r'\s*(\d+(?:\.\d+)?)\s*[–-]\s*(\d+(?:\.\d+)?)\s*', attrs['time'])
                if not times or _decimal(times[1]) != _decimal(line['start']) or _decimal(times[2]) != _decimal(line['end']):
                    raise ValueError('Dialogue time attribute conflicts with actual timeline')
        start, end = match.start(), match.end()
        replayed_block = False
        # Re-projecting a native response or compiling its approved image list
        # replaces our complete prior speech block, rather than duplicating it.
        for prior in (render_line(segment, line), render_line(segment, line, resolved)):
            at = detail.find(prior)
            while at >= 0 and not (at <= match.start() and at + len(prior) >= match.end()):
                at = detail.find(prior,at+1)
            if at >= 0:
                start, end = at, at + len(prior)
                replayed_block = True
                break
        if start == match.start():
            # A precise adjacent speech frame is redundant metadata. Never
            # consume the surrounding sentence: it may contain a real action.
            entry = speaker(segment,line)
            labels = list(entry['names']) + list(entry['asset_ids'])
            if not entry['character_id'] and line['speaker'].strip().casefold() in {'旁白','narrator','narration'}:
                labels += ['Narrator','The narrator']
            before = detail[:start]
            for label in sorted(labels,key=len,reverse=True):
                framing = re.search(re.escape(label) + r'(?:\s*\(S\d+\))?\s+(?:says|speaks|asks|replies)\s*[:,]\s*$',before)
                if framing:
                    start = framing.start();break
            if start == match.start():
                framing = re.search(r'\(S\d+\)\s*[:,]\s*$',before)
                if framing:start = framing.start()
            if start == match.start():
                # A source action may precede the speech verb, e.g. "X turns
                # and says:". Keep the entire action and consume only the
                # adjacent, now-redundant audible framing verb and connector.
                framing = re.search(r'(?:\band\s+)?\b(?:says|speaks|asks|replies)\s*[:,]\s*$',before)
                if framing:start = framing.start()
        replacement=render_line(segment,line,resolved)
        if not replayed_block and start < match.start() and detail[:start].rstrip() and detail[:start].rstrip()[-1] not in '.!?\n':
            replacement='. '+replacement
        replacements.append((start, end, replacement))
    for start, end, replacement in reversed(replacements):
        detail = detail[:start] + replacement + detail[end:]
    # Old numeric voice labels are redundant metadata, not source actions.
    # Preserve every other byte of an API's complete canonical direction.
    pieces = re.split(r'(<d>.*?</d>)', detail, flags=re.S)
    for index in range(0, len(pieces), 2):
        value = pieces[index]
        for line in speech:
            entry=speaker(segment,line)
            from storyboard_reference_overflow import speech_identity
            owner=speech_identity(segment,line) or line.get('speaker_asset_id') or f"Voice {entry['number']}"
            for label in (line['speaker'],json.dumps(line['speaker'],ensure_ascii=False)):
                # Replace only a proven exact label; retain everything after
                # its delimiter, including action/sound on the very same line.
                value=re.sub(r'\b[Ss]peaker\s*=\s*'+re.escape(label)+r'\s*;',
                    lambda _m:'The audible speaker is '+owner+'. ',value)
        value = re.sub(r'(?<![\w])voice_mode\s*=\s*(spoken|internal|off_screen|voice_over)',
            lambda m: {'spoken': 'audible on-screen speech', 'internal': 'the original owner\'s inner voice',
                       'off_screen': 'audible speech from outside the frame', 'voice_over': 'an off-screen voiceover'}[m[1]], value)
        pieces[index] = value
    fields['detailed_description'] = ''.join(pieces)
    return format_envelope(fields)


RULE = '''H3 SPEECH EXECUTION: Keep actual speech in structured dialogue with exact
speaker ownership, audible words, start/end time and voice_mode as technical JSON.
The caller assigns independent S voice numbers once in actual first-audible order
for this target video and reuses them across all shots. Image Subject ordinals are
independent. Silent characters have no S. Do not guess Picture/Subject or S numbers
in prose. Write all six execution fields in English, except the exact audible
words inside dialogue tags and exact story-required physical writing quoted on
its actual in-scene carrier. Refer to registered people by their supplied asset
IDs; do not translate or transliterate their names or invent an English identity.
Do not put speaker/time/tone/action labels inside spoken words. The caller
renders plain <d>[Chinese] exact Chinese words</d> or <d>[English] exact English
words</d>, with natural English ownership, delivery and timing outside the tags.
Offscreen and internal voices keep the same original person's voice identity;
visible listeners never lip-sync. Narration needs no image identity. A voiceover
uses 'says in an off-screen voiceover', followed by an explicit closed-mouth
direction for every visible person. Preserve all non-speech actions and physical
in-scene writing. No translation, additional audio planning or review call.
'''
