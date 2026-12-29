"""Versioned source syntax for NEW human-confirmed production drafts.

This module never edits stored drafts, original text, IDs, offsets or voice
ownership. It shares the V3 speaker/direction grammar used by asset analysis
and storyboard source extraction. Plain untyped prose remains untyped prose.
"""
from copy import deepcopy
import hashlib
import re
from source_voice_syntax_v4 import PERSON_DIALOGUE, voice_source

POLICY = 'CONFIRMED_SOURCE_DIRECTIONS_V1'
PARSER_CONTRACT = 'production-draft-readable-source-v2'
CURRENT_POLICY = 'CONFIRMED_SOURCE_DIRECTIONS_V2'
INLINE_DIRECTION_POLICY = 'CONFIRMED_SOURCE_DIRECTIONS_V3'
CAST_ROSTER_POLICY = 'CONFIRMED_SOURCE_DIRECTIONS_V4_CAST_ROSTER'
MARKED_DIALOGUE_POLICY = 'CONFIRMED_SOURCE_DIRECTIONS_V5_MARKED_DIALOGUE'
CURRENT_PARSER_CONTRACT = 'production-draft-readable-source-v3'
# Only new confirmations opt in. Never reinterpret earlier turn IDs on reload.
VISUAL_ROLES_POLICY = 'CONFIRMED_SOURCE_DIRECTIONS_V6_VISUAL_ROLES'
MARKED_POLICIES = frozenset((MARKED_DIALOGUE_POLICY, VISUAL_ROLES_POLICY))
CAST_POLICIES = MARKED_POLICIES | {CAST_ROSTER_POLICY}
INLINE_POLICIES = CAST_POLICIES | {INLINE_DIRECTION_POLICY}
MODERN_POLICIES = INLINE_POLICIES | {CURRENT_POLICY}
SUPPORTED_POLICIES = MODERN_POLICIES | {POLICY}
BLOCK_KEY = 'production_source_projection'


def grammar(policy):
    if policy in INLINE_POLICIES:
        import source_voice_syntax_v5 as syntax
    elif policy == CURRENT_POLICY:
        import source_voice_syntax_v4 as syntax
    elif policy == POLICY:
        import source_voice_syntax_v3 as syntax
    else:
        raise ValueError('Unsupported confirmed source projection contract')
    return syntax


def parser_contract(policy):
    grammar(policy)
    return CURRENT_PARSER_CONTRACT if policy in MODERN_POLICIES else PARSER_CONTRACT


class SourceProjectionRejected(ValueError):
    request_started = False
    local_input_failure = True

    def __init__(self, code, block_id):
        self.code = code
        self.block_id = block_id
        super().__init__('原稿括注或声源标记冲突（' + code + '，' + str(block_id)
                         + '）；原文已保留，未提交模型请求。')


def _sha(value):
    return hashlib.sha256(value.encode('utf8')).hexdigest()


def original_view(block):
    """Only a source-bound new projection can select its unchanged raw view."""
    marker = block.get(BLOCK_KEY)
    if marker is None:
        return None
    if (not isinstance(marker, dict) or marker.get('policy') not in SUPPORTED_POLICIES
            or not isinstance(block.get('text'), str)
            or marker.get('source_text_sha256') != _sha(block['text'])
            or block.get('production_text') != block['text']):
        raise ValueError('Confirmed source projection differs from original source')
    return block['text'].strip()


def storyboard_voice_mode(value, legacy_mode,*,numbered=False,policy=POLICY):
    """Exact V3 voice spelling for a new confirmed source, never old jobs.

    The older storyboard parser conflates OS with O.S. after removing dots,
    and does not know the full V3 explicit phone/offscreen spellings. Asset
    metadata has a coarser offscreen mode; this adapter preserves the actual
    source tag when mapping to the storyboard's three voice channels.
    """
    if policy in MODERN_POLICIES:
        parsed = grammar(policy).parse_label(value, numbered=numbered)
        if parsed is None:
            raise ValueError('SOURCE_SPEAKER_SYNTAX_UNRESOLVED')
        if parsed['voice_channel']:
            return parsed['voice_channel']
        from asset_source_speaker_policy import _GENERIC_VOICES
        return 'voice_over' if parsed['name'].casefold() in _GENERIC_VOICES else legacy_mode
    grammar(policy)
    from source_voice_syntax_v3 import parse_label, _annotations
    if numbered:
        from source_numbered_speaker_compat import parse_label
    from source_voice_syntax import VOICE
    parsed = parse_label(value)
    if parsed is None:
        raise ValueError('SOURCE_SPEAKER_SYNTAX_UNRESOLVED')
    if parsed['voice_mode'] == 'internal':
        return 'internal'
    if parsed['voice_mode'] is None:
        from asset_source_speaker_policy import _GENERIC_VOICES
        if parsed['name'].casefold() in _GENERIC_VOICES:
            return 'voice_over'
        return legacy_mode
    stripped = value.strip()
    first = re.search('[（(]', stripped)
    if first:
        annotations, _ = _annotations(stripped[first.start():])
        keys = [re.sub(r'[ \t_\-]+', '', row['text']).casefold()
                for row in annotations]
    else:
        attached = re.search(r'(V\.?O\.?|O\.?S\.?)$', stripped, re.I)
        keys = [attached[1].casefold()] if attached else []
    modes = {'voice_over' if key in ('vo', 'v.o.', 'v.o', 'voiceover')
             else 'off_screen' for key in keys if VOICE.get(key) == 'offscreen'}
    if len(modes) != 1:
        raise ValueError('CONFLICTING_SOURCE_VOICE_LABELS')
    return next(iter(modes))


def project(records,*,numbered=False,policy=POLICY):
    """Copy explicit syntax into source-bound speech and direction fields.

    Names mentioned inside a direction never become speakers. Both before-
    colon and leading body parentheses are retained as exact source spans,
    while only spoken_text is placed in the speech preview. Unknown voice
    claims and contradictory tags stay errors, rather than becoming dialogue.
    """
    syntax = grammar(policy)
    PREFIX, units, parse_label, line = syntax.PREFIX, syntax.units, syntax.parse_label, syntax.line
    if policy in MODERN_POLICIES:
        units = lambda value: syntax.units(value, numbered=numbered)
        parse_label = lambda value: syntax.parse_label(value, numbered=numbered)
        line = lambda value: syntax.line(value, numbered=numbered)
    elif numbered:
        from source_numbered_speaker_compat import units,parse_label,line
    from asset_source_speaker_policy import (
        _METADATA_HEADERS, _PHYSICAL_HEADERS, _GENERIC_VOICES,
    )

    result = deepcopy(records)
    from source_display_roles import DEVICE_LABEL, panel_line
    from source_voice_syntax_v4 import DEVICE_VOICE
    marked_dialogue = policy in MARKED_POLICIES
    visual_roles = policy == VISUAL_ROLES_POLICY
    known_names = set()
    if marked_dialogue:
        for record in records:
            if record.get('kind') == 'context':
                cast = syntax.CAST_LABEL.match(syntax.mask_action_marks(record['text']))
                if cast:
                    known_names.update(name.strip().casefold() for name in re.split(r'[,，、;；]', cast[1]))
            if record.get('kind') != 'dialogue' or not record.get('speaker'):
                continue
            try:
                speaker = parse_label(record['speaker'])
            except ValueError:
                continue  # The normal projection reports any syntax issue.
            if speaker:
                known_names.add(speaker['name'].casefold())
    for block in result:
        text = block['text']
        kind = block.get('kind')
        if block.get('analysis_only') is True:
            continue
        if (visual_roles and kind not in ('scene', 'episode', 'context', 'blank') and panel_line(text)):
            # A visible label is not a character or speech. Keep the original
            # offsets and source text for the per-shot lettering directory.
            block.update(kind='action', speaker='', uncertain=False)
            for field in ('production', 'voice_source', 'source_utterances', 'source_performance'):
                block.pop(field, None)
            block['source_screen_label'] = True
            continue
        marked_view = (syntax.marked_speaker_view(text, known_names, numbered=numbered)
                       if marked_dialogue and kind in ('action', 'dialogue', 'narration', 'unknown') else None)
        if marked_view is None and kind not in ('dialogue', 'narration', 'unknown', None, ''):
            continue
        parse_text = marked_view if marked_view is not None else text
        first = parse_text.splitlines()[0] if parse_text.splitlines() else ''
        prefix = PREFIX.match(first)
        if prefix is None:
            continue
        label = prefix[1].strip()
        base = re.split('[（(]', label, maxsplit=1)[0].strip().casefold()
        if base in _METADATA_HEADERS or base in _PHYSICAL_HEADERS:
            continue
        try:
            rows = units(parse_text)
            if not rows:
                continue
            owners = {(row['name'], row['voice_mode'], row.get('voice_channel')) for row in rows}
            if len(owners) != 1:
                raise ValueError('MULTIPLE_SOURCE_SPEAKERS_OR_VOICES')
            first_row = rows[0]
            # Validate any already-typed owner rather than silently replacing it.
            previous = block.get('speaker')
            if previous:
                prior = parse_label(previous)
                if (prior is None or prior['name'] != first_row['name']
                        or prior['voice_mode'] not in (None, first_row['voice_mode'])):
                    raise ValueError('SOURCE_SPEAKER_METADATA_CONFLICT')
            source_hash = _sha(text)
            mode = first_row['voice_mode'] or (
                'offscreen' if base in _GENERIC_VOICES else 'onscreen')
            # Verify the finer storyboard voice channel at confirmation time;
            # asset-domain offscreen alone cannot express contradictory tags.
            storyboard_voice_mode(label, 'voice_over' if base in _GENERIC_VOICES else 'spoken',numbered=numbered,policy=policy)
            utterances = [{
                'speaker': row['name'], 'voice_mode': row['voice_mode'],
                'spoken_text': part['text'], 'start': part['start'],
                'end': part['end'], 'line_index': row['line_index'],
            } for row in rows for part in (row.get('speech_fragments') or
                ([{'text':row['spoken_text'],'start':row['speech_start'],'end':row['speech_end']}]
                 if row['spoken_text'] else []))]
            performances = [{
                **span, 'speaker': row['name'], 'voice_mode': row['voice_mode'],
                'source_text_sha256': source_hash,
            } for row in rows for span in row['performance_spans']]
            if any(text[span['start']:span['end']] != span['source_text']
                   for span in performances):
                raise ValueError('SOURCE_DIRECTION_SPAN_MISMATCH')
            speech = '\n'.join(item['spoken_text'] for item in utterances)
            chinese = bool(re.search('[\u3400-\u9fff]', speech))
            production = {
                'speaker': first_row['name'], 'source_speaker': first_row['name'],
                'source_label': label, 'voice_mode': mode,
                'english': '' if chinese else speech,
                'chinese': speech if chinese else '',
                'spoken_text': speech, 'source_text': text,
                'translation_needed': False,
                'block_id': block['id'], 'identity': first_row['name'],
                'display_speaker': first_row['name'],
            }
            classification = voice_source(first_row['name'], mode)
            if visual_roles and DEVICE_LABEL.fullmatch(first_row['name'].strip()):
                classification = DEVICE_VOICE
            if visual_roles and classification == DEVICE_VOICE and not first_row['voice_mode']:
                production['voice_mode'] = 'offscreen'
                for utterance in utterances:
                    utterance['voice_mode'] = 'offscreen'
            if classification != PERSON_DIALOGUE:
                block['voice_source'] = classification
            block.update(
                kind='dialogue' if utterances else 'action',
                speaker=first_row['speaker'], uncertain=False,
                production_text=text, production=production,
                source_performance=performances, source_utterances=utterances,
            )
            block[BLOCK_KEY] = {'policy': policy, 'source_text_sha256': source_hash}
            if marked_view is not None:
                block[BLOCK_KEY]['marked_dialogue'] = True
        except (ValueError, TypeError, KeyError) as error:
            # A non-speaker colon sentence has no syntactic person projection.
            # units raises MULTILINE... when line() is None; leave plain single
            # non-person prose untouched instead of manufacturing an identity.
            try:
                first_parse = line(first)
            except ValueError:
                first_parse = False
            if first_parse is None and len(text.splitlines()) == 1:
                continue
            code = str(error)
            if not re.fullmatch('[A-Z_]{1,80}', code):
                code = 'SOURCE_PROJECTION_INVALID'
            raise SourceProjectionRejected(code, block.get('id')) from error
    if visual_roles:
        from source_chibi_form import project_forms
        project_forms(result)
    return result
