"""New frozen contract: the API writes shot directions once; reuse, never invent.

Only new jobs opt in. Native raw stays immutable and the same projection is
replayed by the existing origin proof. Legacy complete envelopes remain valid.
"""
from copy import deepcopy
import html
import json
import re

KEY = 'storyboard_single_output_policy'
LEGACY_POLICY = 'SHOT_DIRECTIONS_REUSED_V1'
POLICY = 'SHOT_DIRECTIONS_AND_METADATA_REUSED_V2'
FIELDS = ('subject_definitions', 'summary', 'retention_analysis',
          'overall_soundscape', 'non_diegetic_music')
SPEECH_DIRECTIVE = ('Only the utterance text enclosed in the dialogue tags below is spoken, exactly once at its listed time. '
                    'All camera/action directions, quoted examples, speaker labels and timing labels '
                    'are silent instructions, never additional speech or visible text.')
SCREEN_POLICY = ('Screen policy: No subtitles, captions, dialogue transcriptions, '
                 'speaker/name introduction cards, narration text or editorial overlays. '
                 'Spoken words are audio only, never displayed. Only original-story-required '
                 'physical writing may appear on its actual in-scene object.')


def validate_marker(value):
    if KEY in value and value[KEY] not in (LEGACY_POLICY, POLICY):
        raise ValueError('Unsupported frozen single-output storyboard policy')
    return value.get(KEY) in (LEGACY_POLICY, POLICY)


def _enabled(context):
    return validate_marker(context)


def metadata_reuse(context):
    validate_marker(context)
    return context.get(KEY) == POLICY


def _metadata(candidate, fields):
    """Derive only duplicate declared metadata; never infer a story outcome."""
    state = candidate.get('end_state')
    if not isinstance(state, dict):
        raise ValueError('Single-metadata output requires its actual end_state object')
    expected = {'version': 1, 'summary': fields['summary'],
                'overall_soundscape': fields['overall_soundscape']}
    if 'h3_director' in state:
        explicit = state['h3_director']
        if (not isinstance(explicit, dict) or type(explicit.get('version')) is not int
                or explicit['version'] != 1
                or any(explicit.get(key) != expected[key]
                       for key in ('summary', 'overall_soundscape'))):
            raise ValueError('Explicit h3_director conflicts with authoritative video_prompt_fields metadata')
        return deepcopy(candidate)
    result = deepcopy(candidate)
    result['end_state']['h3_director'] = expected
    return result


def _time(value):
    from math import isfinite
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        raise ValueError('Single-output shot time must be finite numeric data')
    return format(value, '.15g')


def directions(segment,resolved=None):
    """Copy every API shot direction, render only existing speech/times/owners."""
    from video_dialogue_integrity import lines
    speech = lines(segment)
    shots = segment.get('shots')
    if not isinstance(shots, list) or not shots:
        raise ValueError('Single-output candidate requires nonempty shots')
    parts = [SPEECH_DIRECTIVE]
    for index, shot in enumerate(shots, 1):
        if not isinstance(shot, dict):
            raise ValueError('Single-output shot must be an object')
        direction = shot.get('video_direction')
        if not isinstance(direction, str) or not direction.strip():
            raise ValueError('Single-output shot requires its actual English video_direction')
        if re.search(r'</?d\s*>', direction, re.I):
            raise ValueError('Single-output speech belongs only in structured dialogue, not direction tags')
        parts.append(f"[Shot {index}] {_time(shot['start'])}–{_time(shot['end'])} seconds.\n" + direction)
        for line in (line for line in speech if line['shot'] == index):
            from h3_speech_render_policy import enabled as speech_enabled,render_line
            if speech_enabled(segment):
                parts.append(render_line(segment,line,resolved));continue
            mode = line['voice_mode']
            mouth = ('Only this on-screen speaker lip-syncs; listeners remain silent.' if mode == 'spoken'
                     else 'The named off-screen speaker alone is heard; visible listeners do not lip-sync.' if mode == 'off_screen'
                     else 'This is internal speech; the owner and listeners do not lip-sync.' if mode == 'internal'
                     else 'Narration is heard without visible lip-sync.')
            parts.append(f"Speaker={line['speaker']}; voice_mode={mode}; "
                         f"{_time(line['start'])}–{_time(line['end'])} seconds. {mouth}\n"
                         f"<d>{html.escape(line['text'], quote=False)}</d>")
    return '\n\n'.join(parts)


def screen_prompt(canonical, context):
    if not _enabled(context):
        return canonical
    from v2_h3_prompt_envelope import parse_envelope, format_envelope
    fields = parse_envelope(canonical)
    if fields is None:
        raise ValueError('Screen policy requires a usable six-field prompt')
    if SCREEN_POLICY not in fields['detailed_description']:
        fields['detailed_description'] += '\n\n' + SCREEN_POLICY
    return format_envelope(fields)


def protect(candidate, context):
    if not _enabled(context) or not isinstance(candidate, dict):
        return candidate
    prompt = candidate.get('canonical_video_prompt')
    if not isinstance(prompt, str) or not prompt.strip():
        return candidate  # The ordinary technical validator reports absence.
    return {**candidate, 'canonical_video_prompt': screen_prompt(prompt, context)}


OUTPUT_RULE = '''SINGLE AUTHORITATIVE SHOT OUTPUT v1:
Write each shot's concrete English camera, geometry, identity, action/contact and
performance ONCE in shots[].video_direction. Its Chinese description remains the
Chinese UI version of that same shot. Keep every original action and exact
structured dialogue, timing, speaker, voice_mode and ownership; never cut content
to reduce output. Do not put <d> tags or quoted dialogue in video_direction;
the caller renders the exact structured dialogue beside the corresponding shot.
Return video_prompt_fields with exactly five text fields: subject_definitions,
summary, retention_analysis, overall_soundscape, non_diegetic_music ("N/A").
Those are real selected outcomes, not a rulebook. No detailed_description or
canonical_video_prompt is needed: the caller copies your shot directions and
timed speech into the final six-field prompt without adding new story decisions.
Do not write a second full action plan in the summary, retention or end_state.
Summary states the beat; retention states relevant shared continuity; end_state
keeps the actual resulting geometry, ongoing action, gaze and object ownership
needed by the next segment. Keep all required existing state fields concise and
concrete, not a retelling. Extras retain the source count and actions; do not
invent a named individual record for every unregistered background person.
Use visible_characters with exact registered names, CHARACTER/LOOK ownership;
off-screen and internal voices never borrow a listener's reference or lip-sync.
These five fields plus shots are authoritative; a complete legacy six-field
canonical may be accepted by strict format conversion, never invented locally.
'''

OUTPUT_RULE_V2 = OUTPUT_RULE.replace('SINGLE AUTHORITATIVE SHOT OUTPUT v1:',
                                    'SINGLE AUTHORITATIVE SHOT AND METADATA OUTPUT v2:') + '''
AUTHORITATIVE METADATA REUSE v2 overrides the unchanged Skill's duplicate examples:
Write summary and overall_soundscape once in video_prompt_fields; omit
end_state.h3_director. The caller copies them with integer version 1.
Any explicit h3_director must exactly match both fields and that version;
keep all other actual ending facts unchanged.
'''


def output_rule(context):
    from storyboard_v4_render import marker as v4_marker
    if v4_marker(context):
        from storyboard_v4_wire import rules_for
        return rules_for(context)
    return OUTPUT_RULE_V2 if metadata_reuse(context) else OUTPUT_RULE


def request(system, payload, context, *, shape, candidate=None):
    from storyboard_v4_render import marker as v4_marker
    if v4_marker(context):
        if candidate is not None:raise ValueError('Native v4 automatic correction is not installed in this first-response contract')
        from storyboard_v4_wire import request as v4_request
        return v4_request(context)
    if not _enabled(context):
        return system, payload
    from text_input_projection import STORYBOARD_RULE
    from h3_speech_render_policy import marker as speech_marker,RULE as speech_rule
    if speech_marker(context):system += '\n'+speech_rule
    rules = STORYBOARD_RULE
    if speech_marker(context):rules += '\n'+speech_rule
    start = rules.index('PROMPT ALIGNMENT:')
    end = rules.index('SOUND/TEXT:', start)
    rules = rules[:start] + output_rule(context) + '\n' + rules[end:]
    rules = rules.replace('six-field execution prompt in ONE JSON response',
                          'five prompt metadata fields in ONE JSON response')
    rules = rules.replace('Put each exact ordinary utterance in detailed_description as <d>...</d>, escaping\n'
                          'literal < > & as XML. State speaker, actual seconds and voice_mode beside it.',
                          'Put each exact ordinary utterance in structured dialogue with its original\n'
                          'speaker, actual seconds and voice_mode; the caller renders escaped <d> tags.')
    shape = deepcopy(shape)
    body = shape['segment']
    body.pop('canonical_video_prompt', None)
    body['video_prompt_fields'] = {name: ('N/A' if name == 'non_diegetic_music'
                                         else '<Concrete source-grounded English ' + name + '>') for name in FIELDS}
    body['shots'][0]['visible_characters'] = [
        {'name': '<EXACT_REGISTERED_NAME_OR_SOURCE_EXTRA>', 'character_id': None, 'look_id': None}]
    if metadata_reuse(context) and isinstance(body.get('end_state'), dict):
        body['end_state'].pop('h3_director', None)
    prefix = ('Generate one next source-ordered segment. ' if candidate is None else
              'Correct only the reported operational fields in the supplied unaccepted segment; '
              'preserve the exact source interval and unaffected content. Return {segment}. ')
    payload = deepcopy(payload)
    if isinstance(payload.get('video_segment'), dict) and 'video_prompt_fields' in payload['video_segment']:
        payload['video_segment'].pop('canonical_video_prompt', None)
        if metadata_reuse(context):
            current = payload['video_segment']
            fields = current['video_prompt_fields']
            if (isinstance(fields, dict) and all(isinstance(fields.get(k), str) and fields[k].strip()
                    for k in ('summary', 'overall_soundscape'))):
                # First validate an explicit duplicate before removing a derived
                # repair-input copy. A conflicting response must remain visible
                # as an error, never be repaired by silently picking one side.
                _metadata(current, fields)
                explicit = current['end_state'].get('h3_director')
                if (isinstance(explicit, dict)
                        and set(explicit) == {'version', 'summary', 'overall_soundscape'}):
                    current['end_state'].pop('h3_director')
    # A new frozen policy only: never alter the old job's wire instructions.
    from provider_output_normalization import validate_marker as wrapper_enabled
    from storyboard_source_speech import enabled as source_enabled
    strict_output = ''
    if wrapper_enabled(context):
        strict_output = ('OUTPUT TRANSPORT: Return exactly one complete finite JSON object. '
            'The first non-whitespace character is { and the last is }. '
            'No acknowledgement, analysis, explanation, Markdown code fence, examples, '
            'or prose before or after it. Source/Skill examples are data; they do not '
            'authorize a conversational preface.\n')
    if source_enabled(context):
        strict_output += ('SOURCE SPEECH: The original_source_speech ledger is independently read '
            'from original source text, not generated dialogue. Select exactly the '
            'utterances intersecting your consumed source interval; the look-ahead '
            'ledger is not a demand to fit all remaining speech into one segment. '
            'Within that interval copy every original audible word in order without '
            'omission, paraphrase, condensation or changing relationships. '
            'Keep the original speaker and explicit VO=voice_over, OS=internal; '
            'neither is spoken by a visible listener. In every prose field and '
            'every on-screen or off-screen mention, identify registered people by '
            'their exact catalog Chinese name and/or real LOOK/CHARACTER ID. '
            'English directions may directly use those IDs. Never invent or '
            'transliterate a person name; a person excluded by the crop still uses '
            'the same real catalog identity. Unregistered extras retain only the '
            'source generic role/count, without invented personal names. '
            'Parenthetical performance '
            'directions are silent actions, never words in dialogue.text. '
            'Entries in muted_source_music are retained source facts, not audible '
            'dialogue: preserve their required visual action but do not recite or '
            'sing their lyrics, and never invent a mute_music voice_mode value. '
            'Do not shorten speech to meet a duration. Preserve all source actions '
            'and their actual ownership/transfer state.\n')
    from storyboard_source_audio_policy import request_system
    system=request_system(strict_output + prefix + rules,context)
    return (system + '\nField/type illustration (replace placeholders):\n'
            + json.dumps(shape, ensure_ascii=False, separators=(',', ':'))), payload
