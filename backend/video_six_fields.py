"""Render locked video facts as readable H3-style instructions, without authoring story."""
import re

from . import video_constraints
from .director_coaching import compact_execution, CADENCE
from .dialogue_binding import owner as _speaker, speaker_numbers
from .video_tail_continuity import LOCATION_GUIDANCE, LEGACY_LOCATION_GUIDANCE
from .edit_transitions import preserve_shot
from .video_mouth_policy import clean_motion_prose
from .video_voice_profiles import ACCENT_DIRECTIONS, source_staging
from .directing_rules import ORDERED_SPEECH_PACE, SPEECH_CADENCE, PREVIOUS_CADENCE, SPEECH_PACE, SPATIAL_EXECUTION
from .uniform_visual_rules import (
    CIVILIAN, CIVILIAN_VIDEO, NAVY_SHOT_PREFIX, navy_shot_instruction, navy_visual_prose, has_civilian_role,
    PLAIN_SERVICE, WORLD_SHOT_PREFIX, world_shot_instructions, world_visual_prose,
    civilian_visual_prose, PROP_MARKS_AND_WRITING_EN, RETIRED_VIDEO_RULES, VIDEO_EN, has_locked_prop_writing,
    has_markable_prop, has_uniform_role, shot_has_uniform_role, shot_has_markable_prop,
)

# Existing completed videos remain valid; this is the old input fingerprint,
# not a claim that the model-facing prompt still uses the old renderer.
FINGERPRINT_CONTRACT = 'R52_VIDEO_SIX_FIELDS_V2'
CONTRACT = 'R52_VIDEO_SIX_FIELDS_V29'
FIELD_ORDER = ('subject_definitions', 'summary', 'retention_analysis',
               'detailed_description', 'overall_soundscape', 'non_diegetic_music')

# Prompt-only categories. The original stage still selects historical audio.
_VOICE_AGE_BANDS = {'infant': 'infant', 'child': 'child', 'teen': 'teenage',
                    'adult': 'adult', 'elder': 'elder'}
_SYNTHETIC_VOICE = 'generate a voice for this speaker'
STANDARD_MANDARIN = ' in standard Mandarin Chinese'
SILENT_SHOT = 'No speech. Lips stay closed except for scripted nonverbal actions.'
_SILENT_SEGMENT = 'No speech, narration or unintelligible chatter in this segment. All visible mouths remain closed; preserve only explicitly scripted nonverbal mouth actions, never speaking motion.'
RETIRED_SILENCE_EXAMPLES = {
    'No speech, narration or unintelligible chatter in this shot. All visible mouths remain closed; preserve only explicitly scripted nonverbal mouth actions, never speaking motion.': SILENT_SHOT,
    'No speech, narration or unintelligible chatter in this shot. Visible mouths remain closed for speech; preserve required nonverbal sounds such as breathing or crying.': SILENT_SHOT,
    'No speech, narration or unintelligible chatter in this segment. Visible mouths remain closed for speech. Preserve required nonverbal sounds such as breathing or crying.': _SILENT_SEGMENT,
}

DIALOGUE_TAG = re.compile(r'<\s*/?\s*d(?=[\s/>])[^<>\r\n]*>', re.I)
_VISIBLE_SPEECH = ' lip-syncs this line while the mouth is in frame. Keep the planned framing.'
_DIALOGUE_PAIR = re.compile(r'<\s*d(?=[\s/>])[^<>\r\n]*>(?:(?!<\s*/?\s*d(?=[\s/>])).)*<\s*/\s*d\s*>', re.I | re.S)
_CONTINUATION_TAG = re.compile(r'<\s*/?\s*(?:scenetrans|cutoff)\s*>', re.I)
_COMPLETE_SENTENCE_END = re.compile(r'''[.!?。！？]["'”’）)\]】]*\s*$''')
_GENERATED_AUDIO_DEFINITION = re.compile(
    r'^<Audio \d+> is the (?:voice(?:-timbre)?|(?:accent(?:,| and) )?voice timbre(?: and delivery)?) reference for ')


def _without_dialogue(text):
    """Remove spoken markup from text without source-ledger authority."""
    return _CONTINUATION_TAG.sub('', DIALOGUE_TAG.sub('', _DIALOGUE_PAIR.sub('', text)))


def _manual_visual_remainder(row):
    """Discard a generated speech clause, preserving adjacent manual actions."""
    # Match only the renderer's speech header immediately before a dialogue
    # container. Never discard the entire line: it can also contain an action.
    timed = r'At \d{2,}:\d{2}(?:\.\d+)?[–-]\d{2,}:\d{2}(?:\.\d+)?, '
    accent_clause = r'(?:, (?:' + '|'.join(re.escape(text) for text in ACCENT_DIRECTIONS.values()) + r'))?'
    audio_clause = r'(?:, using (?:the accent, |the accent and |the )voice timbre(?: and delivery)? referenced from <Audio \d+>)?'
    row = re.sub(
        f'(?:{timed})?' +
        r'(?:<Subject \d+>|[^<>\r\n]+?) \(S\d+\) '
        r'(?:says(?: from off-screen| in an off-screen voiceover(?: as an internal voice)?)?'
        r'|is heard without assigning the voice to a visible mouth)'
        r'(?: to (?:<Subject \d+>|the assembled group))?' +
        accent_clause + audio_clause + r':\s*(?:<scenetrans>\s*)?(?=<d>)',
        '', row)
    row = re.sub(_DIALOGUE_PAIR.pattern + r'(?:\s*<(?:scenetrans|cutoff)>)*\.?', '', row, flags=re.I | re.S)
    row = _without_dialogue(row)
    row = re.sub(
        r'Voice: (?:use matching <Audio \d+> as a voice reference|'
        + re.escape(_SYNTHETIC_VOICE) + '(?:' + re.escape(STANDARD_MANDARIN) + r')?'
        + r')(?: \([^()\r\n]*\))?\.', '', row)
    return '' if not row.strip(' .\t') else row.strip()


def _timestamp(value):
    milliseconds = round(float(value or 0) * 1000)
    minutes, milliseconds = divmod(milliseconds, 60000)
    seconds, milliseconds = divmod(milliseconds, 1000)
    return f'{minutes:02d}:{seconds:02d}.{milliseconds:03d}'


def _cut_timestamp(value):
    from decimal import Decimal
    whole, _, fraction = format(Decimal(str(value)), 'f').partition('.')
    return f'00:{int(whole):02d}.{fraction.ljust(3, "0")}'


def _mapper(mapping):
    keys = sorted((k for k in mapping if isinstance(k, str) and k), key=len, reverse=True)
    if not keys:
        return lambda value: '' if value is None else _without_dialogue(str(value))
    pattern = re.compile(r'(?<![A-Za-z0-9_])(?:' + '|'.join(map(re.escape, keys)) + r')(?![A-Za-z0-9_])')
    return lambda value: _without_dialogue(pattern.sub(lambda m: mapping[m.group()], '' if value is None else str(value)))


def _describe(value, map_text):
    if isinstance(value, dict):
        labels = {'person_ref': 'person', 'prop_ref': 'object', 'scene_ref': 'scene',
                  'person_states': 'people', 'prop_states': 'objects'}
        return '; '.join(labels.get(k, _without_dialogue(str(k))) + ': ' + _describe(v, map_text) for k, v in value.items() if v not in (None, '', [], {}))
    if isinstance(value, list):
        return ' | '.join(_describe(v, map_text) for v in value)
    return map_text(value)


def _has_locked_prop(wire, shots):
    fields = (wire.get('segment') or {}).get('video_prompt_fields') or {}
    if wire.get('marked_prop_reference') or has_locked_prop_writing(fields.get('shot_text_directory')):
        return True
    if any(shot_has_markable_prop(shot) for shot in shots):
        return True
    labels = wire.get('asset_labels') or {}
    text_props = wire.get('text_only_props') or {}
    return any(has_markable_prop(labels.get(ref)) or has_markable_prop(text_props.get(ref))
               for shot in shots for ref in shot.get('prop_refs') or ())


def _legacy_segment_constraints(wire):
    """Only add segment-relevant rules, using locked visual/dialogue facts."""
    segment = wire.get('segment') or {}
    shots = segment.get('shots') or []
    lines = wire.get('dialogue') or []
    ordered_speech = any('start' not in line and 'end' not in line for line in lines)
    speech_lock = ('Each line fixes its speaker, order, delivery and voice.' if ordered_speech
                   else 'The timed line fixes its speaker, timing, delivery and voice.')
    rules = ['Speak only the words inside the dialogue tags, excluding language markers such as [Chinese] and [English]. '
             + speech_lock + ' Names inside the tag are part of that speaker’s words. The same speaker says every clause, even after another person is named or shown reacting. No overlaid subtitles or captions, corner text, name cards, logos, watermarks or other text overlays anywhere in the frame. Preserve source-required writing only on its physical in-scene object or its scripted in-world display; speak it only when it is also inside a dialogue tag.']
    audible = [line for line in lines if line.get('text') and line.get('delivery') != 'visual_only']
    if audible:
        rules.append(video_constraints.ORDERED_SPEECH_OWNERSHIP if ordered_speech else video_constraints.SPEECH_OWNERSHIP)
        rules.append(ORDERED_SPEECH_PACE if ordered_speech else SPEECH_PACE)
    else:
        rules.append(_SILENT_SEGMENT)
    rules.append('Use each shot’s selected location reference for its actual space, including close-ups, listener reactions and empty cutaways. Never substitute a nearby or similar room or carry an abandoned location into a new scene. Preserve the locked time of day across this continuous scene. Do not change from day to night or night to day unless the locked directing plan explicitly calls for a time transition. Location references guide layout, scale and furnishings. Compose the shot with natural depth, occlusion and parallax; never display or animate a flat crop of a location reference. Only an explicitly supplied frame anchor sets an actual frame. Use location images for space; their lighting does not override the locked day or night. A reverse shot, empty cutaway, fade or black frame alone does not establish a new day.')
    if any(len(shot.get('visible_characters') or []) > 1 for shot in shots) or any(item.get('shared_group_image') for item in wire.get('image_directory', [])):
        rules.append('Keep each person distinct; follow the locked action owner and recipient, and never transfer an action or reverse its participants.')
    if len(shots) > 1 or any(len(shot.get('visible_characters') or []) > 1 for shot in shots):
        rules.append(SPATIAL_EXECUTION)
    turn_shots = {}
    for index, shot in enumerate(shots):
        for part in shot.get('dialogue') or []:
            turn = part.get('turn_ref')
            if turn:
                turn_shots.setdefault(turn, set()).add(index)
    if any(len(indices) > 1 for indices in turn_shots.values()):
        rules.append('When one speaker’s turn continues across a planned cut, keep the same voice and consecutive words naturally continuous; do not restart the turn or add a pause solely for the cut.')
    from .edit_transitions import RULE
    from .scene_reference_integrity import shot_time
    rules.extend([RULE, video_constraints.OVERLAYS])
    for index,shot in enumerate(shots,1):
        timing=shot_time(shot.get('director_plan'))
        if timing:rules.append(f'Shot {index}: locked story time is {timing}; retain it regardless of reference-image lighting.')
    for shot,actions in (wire.get('source_actions') or {}).items():
        if actions:
            rules.append(f'Shot {shot}, required source action and outcome (silent staging; perform once): '+ ' '.join(_without_dialogue(a) for a in actions))
    for shot,actions in (wire.get('screen_actions') or {}).items():
        for action in actions:
            rules.append(f'Shot {shot}, in-world screen action from the script (visual only): '+_without_dialogue(action))
    return rules


_CUTOFF_END = 'End this clip naturally after exactly the supplied words, without swallowing, adding or repeating words.'
_RENDERED_CADENCE = (
    'The first assigned line resumes ',
    'The last assigned line continues ',
    'The next words of this turn are assigned ',
    'End this clip naturally after exactly the supplied words',
)


def _clip_position(link):
    number = re.fullmatch(r'SEG(\d+)', str(link.get('segment') or ''))
    shot = link.get('shot')
    if number and type(shot) is int:
        return f'segment {int(number[1])}, shot {shot}'
    return None


def _performance(wire):
    authored = (wire.get('segment') or {}).get('video_prompt_fields') or {}
    return authored.get('performance') or {}


def refresh_sound_rules(text, wire=None):
    """Replace renderer-owned lines only. Never rewrite an action, quoted line or sign."""
    from .shot_sound_rules import EXECUTION, NONVERBAL, PREVIOUS_EXECUTION, recording_rule
    from .uniform_visual_rules import map_visual_prose
    target = recording_rule(wire) if wire is not None else EXECUTION
    old = {
        PREVIOUS_EXECUTION: target,
        PREVIOUS_CADENCE: SPEECH_CADENCE,
        PREVIOUS_CADENCE.replace('short, quiet turn-taking pauses', 'brief breaths and turn-taking beats'): SPEECH_CADENCE,
        video_constraints.PREVIOUS_MUSIC: video_constraints.MUSIC,
        SPEECH_CADENCE.replace('short, quiet turn-taking pauses', 'brief breaths and turn-taking beats'): SPEECH_CADENCE,
        'Connect each complete phrase at a conversational pace. Keep pauses quiet. Carry tension in the face and gestures. Keep the same voice and intonation across a continuing line.': SPEECH_CADENCE,
        'The last assigned line continues in the next clip. Deliver it as part of the ongoing turn and leave only its planned closing breath or action.':
            'The last assigned line continues in the next clip. Deliver it as part of the ongoing turn and leave only its planned pause or action.',
        'Play each scripted breath, cry or action sound once, in the shot where it occurs. Across cuts, carry only sound that is still continuing.': target,
        **RETIRED_SILENCE_EXAMPLES,
    }
    if wire is not None:
        old[NONVERBAL if target == EXECUTION else EXECUTION] = target
    if wire is not None and 'Leave a short natural break after the supplied words.' in text:
        for current in speech_cadence(wire):
            if current.startswith('The next words of this turn are assigned to ') and 'Keep the thought flowing' in current:
                old[current.split('Keep the thought flowing')[0]+'Leave a short natural break after the supplied words.']=current
    if not any(key in text for key in old):
        return text
    def replace(part):
        return re.sub(r'(?m)^[^\r\n]+', lambda m: old.get(m[0], m[0]), part)
    return map_visual_prose(text, replace)


def speech_cadence(wire, *, frozen_legacy=False):
    lines = [line for line in wire.get('dialogue') or () if line.get('text') and line.get('delivery') != 'visual_only']
    if not lines:
        return ()
    rules = [CADENCE if compact_execution(wire) else SPEECH_CADENCE]
    links = wire.get('clip_speech_links') or {}
    start = lines[0].get('part_start')
    if type(start) is int and start > 0 and not lines[0].get('ambiguous_visual'):
        if frozen_legacy:
            rules.append('The first assigned line resumes the same source turn. Continue from the supplied next words with the same voice and continuous performance, without a fresh lead-in.')
        else:
            origin = _clip_position(links.get('in') or {})
            rules.append('The first assigned line resumes ' + ('the turn from '+origin if origin else 'the same source turn')
                         + '. Start with the supplied words in the same voice and without a new lead-in.')
    if lines[-1].get('_continues_after') and not lines[-1].get('ambiguous_visual'):
        following = links.get('out') or {}
        destination = _clip_position(following)
        if frozen_legacy:
            rules.append('The last assigned line continues in the next clip. Deliver it as part of the ongoing turn and leave only its planned pause or action.')
        elif destination:
            rules.append('The next words of this turn are assigned to '+destination+'. '
                         + ('End on the supplied words before the intervening clip.'
                            if following.get('gap') else 'Keep the thought flowing into the next clip without an added pause.'))
    return tuple(rules)


def look_subject(item):
    """A reference sheet describes identity. Only the shot specifies attendance."""
    mode=item.get('cast_mode')
    if mode=='fixed' and type(item.get('group_size')) is int and item['group_size']>1:
        return f"the fixed group of {item['group_size']} distinct members"
    if mode=='crowd':return 'the crowd style reference'
    if mode=='single' and not item.get('shared_group_image'):return 'one character shown across the views'
    return 'the character or group'


def segment_constraints(wire):
    """Emit segment-wide directions once. Each spoken row already binds its own voice and listeners."""
    shots = (wire.get('segment') or {}).get('shots') or []
    audible = [line for line in wire.get('dialogue', []) if line.get('text') and line.get('delivery') != 'visual_only']
    rules = ['No overlaid subtitles, watermarks or editorial text.',
             'Outside assigned speech: '+video_constraints.MOUTH_EXCEPTION]
    if _has_locked_prop(wire, shots):
        rules.append(PROP_MARKS_AND_WRITING_EN)
    if audible:
        if compact_execution(wire):
            rules.append('Speak only tagged words once, omitting language labels. Keep assigned voices and recipients. Only visible speakers articulate their own lines; listeners keep lips closed.')
        else:
            rules.append('Speak only the words inside the dialogue tags, excluding language markers such as [Chinese] and [English]. All text outside those tags is silent. Keep the assigned voice and addressee. Use conversational pacing shaped by each line’s emotion and never rush to fit a cut.')
        rules.extend(speech_cadence(wire))
    if wire.get('local_attire_shots'):
        rules.append(PLAIN_SERVICE)
    elif wire.get('civilian_role_present') or (not wire.get('wardrobe_scoped') and (
            any(has_civilian_role(value) for value in wire.get('uniform_context') or ())
            or any(shot_has_uniform_role(shot, civilian=True) for shot in shots)
            or any(shot_has_uniform_role({'description': action}, civilian=True)
                   for actions in (wire.get('source_actions') or {}).values() for action in actions))):
        rules.append(CIVILIAN_VIDEO)
    elif (wire.get('uniform_role_present') or any(has_uniform_role(value) for value in wire.get('uniform_context') or ())
            or any(shot_has_uniform_role(shot) for shot in shots)):
        if wire.get('navy_wardrobe_shots'):
            rules.append('Keep occupational clothing and equipment unmarked. Follow the scripted setting and the shot wardrobe for each person.')
        else:
            rules.append(VIDEO_EN)
    if any(s.get('scene_ref') for s in shots):
        rules.append(LOCATION_GUIDANCE)
    if len(shots) > 1:
        rules.append('Use direct cuts only at listed points. Preserve screen direction and eyelines within the same scene.')
    elif shots:
        rules.append('Keep this single shot continuous, without editorial effects.')
    portraits=[i for i in wire.get('image_directory', []) if i.get('asset_type')=='LOOK']
    if any(i.get('cast_mode') for i in portraits):
        rules.append('Show only this shot’s cast. Multiple views mean one person. A name or off-camera voice alone adds no one.')
    if any(i.get('cast_mode')=='crowd' for i in portraits):
        rules.append('Use the crowd reference for appearance only. Follow the scripted number and positions per shot. Count each individually pictured member within that group only once.')
    if any(i.get('shared_group_image') for i in portraits):
        rules.append('Keep the pictured group members distinct and follow each assigned action.')
    from .scene_reference_integrity import shot_time
    for index,shot in enumerate(shots,1):
        timing=shot_time(shot.get('director_plan'))
        # A verified English time prefix already carries the same fact per shot.
        if timing and not (shot.get('video_direction') or '').lstrip().casefold().startswith(timing.casefold()+','):
            rules.append(f'Shot {index}: locked story time is {timing}.')
    authored=(wire.get('segment') or {}).get('video_prompt_fields') or {}
    source_proof=authored.get('english_action_input_sha256')
    integrated=False
    if source_proof:
        from .native import digest
        if source_proof!=digest({'source_actions':wire.get('source_actions') or {},'screen_actions':wire.get('screen_actions') or {}}):
            raise ValueError('锁定动作来源已变化，请更新本段英文视频提示词。')
        integrated=True
    if integrated:
        # Every action was issued in the English shot expansion. Do not
        # append the Chinese source ledger a second time.
        pass
    elif 'english_visual_staging' in wire:
        staging = [_without_dialogue(action) for action in wire['english_visual_staging']]
        if any(staging):
            rules.append('Silent on-screen action continuity (visual evidence only): perform the following beats once, '
                         'in order across the matching shots. Preserve each action and result. '
                         'Use only the subjects already assigned to those shots. Follow the selected images for pictured appearances. '
                         'Keep source-required writing in its original language on its physical object. '
                         'Do not narrate these directions or use them as separate sound cues. ' + ' '.join(filter(None, staging)))
    else:
        for shot,actions in (wire.get('source_actions') or {}).items():
            staging = [_without_dialogue(source_staging(a) if wire.get('speaker_accents') or wire.get('voice_source_staging') else a)
                       for a in actions]
            if any(staging):
                rules.append(f'Shot {shot}, required source action and outcome (silent staging; perform once): ' +
                             ' '.join(filter(None, staging)))
    if not integrated:
        for shot,actions in (wire.get('screen_actions') or {}).items():
            for action in actions:
                rules.append(f'Shot {shot}, in-world screen action from the script (visual only): '+_without_dialogue(action))
    return rules


# A legacy bilingual director plan sometimes narrates the meaning of an English
# line. Remove only an explicitly reported speech complement, never an action,
# inscription, physical prop quantity, or the source-owned line itself.
_REPORTED_SPEECH = re.compile(
    r'(?:完整)?(?P<verb>质问|说明|继续完整说出|完整说出)(?P<content>[^，。；！？：:“”「」\n]{2,100})(?=[，。；！？]|$)')
def _legacy_visual_plan(plan, lines):
    if not any(re.search(r'[A-Za-z]{2,}',line.get('text','')) for _,line,_ in lines):
        return plan
    def staging(m):
        content=m['content']
        if re.search(r'并|同时|随后|接着|镜头|画面|特写|字幕|写着|写有|显示|拿起|举起|转身|伸手|落泪|一边|边说|指向|走向|后退|靠近',content):
            return m.group()
        if not (re.search(r'宁愿|才能|不让|所以|必须|为何|为什么|是否',content) or content.endswith('的内容')):
            return m.group()
        return '开口质问' if m['verb']=='质问' else '继续说话' if '继续' in m['verb'] else '开口说明'
    return _REPORTED_SPEECH.sub(staging,plan)


def _cut_links(shots, lines):
    """Link consecutive pieces of the same saved turn across a planned cut."""
    previous = {}
    links = {}
    positions = [index for index, shot in enumerate(shots) for _ in shot.get('dialogue', [])]
    if len(positions) != len(lines):
        return links
    for index, (shot_index, line) in enumerate(zip(positions, lines)):
        key = line.get('turn_ref'), line.get('speaker_ref')
        if not all(key) or line.get('delivery') == 'visual_only':
            continue
        prior = previous.get(key)
        if (prior is not None and prior[1] + 1 == shot_index
                and type(line.get('part_start')) is int and prior[2] == line['part_start']):
            links.setdefault(prior[0], {})['out'] = index
            links.setdefault(index, {})['in'] = prior[0]
        previous[key] = index, shot_index, line.get('part_end')
    return links


def resolved_speakers(shots, lines):
    """Propagate a proven identity through contiguous parts of one saved turn."""
    groups, index_group = {}, {}
    for index, links in _cut_links(shots, lines).items():
        anchor = index_group.get(links.get('in'), index)
        groups.setdefault(anchor, []).append(index)
        index_group[index] = anchor
    for indices in groups.values():
        known = {lines[index]['_resolved_speaker_ref'] for index in indices
                 if lines[index].get('_resolved_speaker_ref')}
        if len(known) == 1:
            for index in indices:
                lines[index]['_resolved_speaker_ref'] = next(iter(known))
        elif len(known) > 1:
            for index in indices:
                lines[index].pop('_resolved_speaker_ref', None)


def dialogue_continuity(shots, lines, voices):
    """Use one locked voice for the contiguous pieces of each spoken turn."""
    cut_links = _cut_links(shots, lines)
    anchors, selected, genders = {}, {}, {}
    for index, links in cut_links.items():
        anchor = anchors.get(links.get('in'), index)
        anchors[index] = anchor
        key = (anchor, _speaker(lines[index]))
        voice = voices[index] if index < len(voices) else {}
        gender = voice.get('gender')
        if gender in ('female', 'male'):
            genders.setdefault(key, set()).add(gender)
        has_stage = voice.get('stage_id', 'unknown') != 'unknown'
        rank = (has_stage and bool(voice.get('evidence_ref')), has_stage, gender in ('female', 'male'))
        if key not in selected or rank > selected[key][0]:
            selected[key] = rank, voice
    # The strongest age evidence and the gender declaration may be on different cuts.
    shared = {}
    for key, (_, voice) in selected.items():
        known = genders.get(key, set())
        if len(known) == 1 and voice.get('gender') not in ('male', 'female'):
            voice = {**voice, 'gender': next(iter(known))}
        shared[key] = voice
    return cut_links, {i: shared[anchor, _speaker(lines[i])] for i, anchor in anchors.items()}



def _speech_mode(line):
    mode = line.get('voice_mode') or 'spoken'
    if (mode == 'spoken' or line.get('ambiguous_os') is True) and line.get('delivery') in (
            'off_screen', 'offscreen', 'visual_and_audio'):
        return 'off_screen'
    return mode


def compile_fields(wire, shot_speech=None):
    """Project saved shots and references; leave wire and quoted dialogue untouched."""
    segment = wire['segment']
    authored = segment.get('video_prompt_fields') or {}
    compact = compact_execution(wire)
    from .cinematic_direction import enabled as cinematic_enabled
    cinematic = cinematic_enabled(authored)
    from .scene_performance import LIGHT_BREAK
    performance = _performance(wire)
    bindings = wire.get('visual_binding_directory') or []
    images = wire.get('image_directory') or []
    accents = wire.get('speaker_accents') or {}
    staging=' '.join(str(shot.get(key) or '') for shot in segment.get('shots', []) for key in ('director_plan','video_direction'))
    garment_action = re.search(r'脱下|穿上|解开衣|披上|递.{0,5}(?:衣|袍)|拿.{0,5}(?:衣服|外套)|\b(?:removes?|puts? on|takes? off|hands?|holds?)\b[^.;]{0,24}\b(?:coat|garment|jacket|shirt|robe)\b',staging,re.I)
    garment_action = garment_action or re.search(r'\b(?:removed outer layer|transferred outer layer|underlying clothes|without (?:the |his |her )?(?:coat|jacket|shirt)|keeps both established gloves|wear the established mask)\b',staging,re.I)
    from .wardrobe_guard import clean_group_description
    speaker_names = {r.get('speaker_ref'): r.get('name') for r in wire.get('speaker_directory', [])}
    people=wire.get('person_directory') or [{'person_ref':k,'name':v} for k,v in speaker_names.items()]
    person_names={r.get('person_ref'):r.get('name') for r in people if r.get('person_ref')}
    for ref,name in speaker_names.items():
        if ref and not person_names.get(ref):person_names[ref]=name
    refs=list(dict.fromkeys([r.get('person_ref') for r in people if r.get('person_ref')]+[b.get('person_ref') for b in bindings if b.get('person_ref')]))
    name_counts={name:sum(person_names.get(ref)==name for ref in refs) for name in set(person_names.values()) if name}
    person_aliases={row.get('person_ref'): [name.strip() for name in row.get('aliases', []) if isinstance(name,str) and name.strip()] for row in people if row.get('person_ref') and isinstance(row.get('aliases', []),list)}
    alias_owners={}
    for ref in refs:
        for candidate in set([person_names.get(ref)] + person_aliases.get(ref, [])):
            if candidate: alias_owners.setdefault(candidate,set()).add(ref)
    from .video_prompt_language import OFF_CAMERA_LISTENER, OFF_CAMERA_MENTION, OFF_CAMERA_SPEAKER, identity_labels
    refs.extend(ref for ref in speaker_names if ref and ref not in refs)
    labels = identity_labels(refs, person_names)
    substitutions, person_subjects, definitions = dict(wire.get('asset_labels') or {}), {}, []
    for index, item in enumerate(images, 1):
        subject = f'<Subject {index}>'
        picture = item.get('tag') or f'<Picture {index}>'
        kind = item.get('asset_type')
        label = {'LOOK': 'the dressed character or group', 'LOCATION': 'the scene', 'PROP': 'the prop'}.get(kind, 'the reference subject')
        if kind == 'LOOK':
            definitions.append(f'{subject} is {look_subject(item)} in {picture}; preserve its identity and base outfit.' + (' Use the base outfit with the layers worn or removed as directed. Never restore an explicitly removed layer.' if garment_action else ''))
        else:
            definitions.append(f'{subject} is {label}, {label} in {picture}. Preserve its established appearance.')
        if item.get('asset_id'): substitutions[item['asset_id']] = subject
        for ref in item.get('matching_binding_refs') or []:
            substitutions[ref] = subject
        for b in bindings:
            if b.get('binding_ref') in (item.get('matching_binding_refs') or []) and b.get('person_ref'):
                person_subjects.setdefault(b['person_ref'], set()).add(subject)
    for aid, details in (wire.get('text_only_props') or {}).items():
        subject = f'<Subject {len(definitions)+1}>'
        definitions.append(f'{subject} is a physical prop without an image reference. {details}')
        substitutions[aid]=subject
    for item in wire.get('text_only_people') or []:
        subject = f'<Subject {len(definitions) + 1}>'
        person = item.get('person_ref')
        label = 'a visible anonymous crowd' if item.get('crowd_reference') is True else 'a visible person'
        definitions.append(f'{subject} is {label} without an image reference. {item.get("text_description") or ""}'.strip())
        if person: person_subjects.setdefault(person, set()).add(subject)
        for b in bindings:
            if b.get('person_ref') == person and b.get('look_ref') == item.get('look_ref'):
                substitutions[b.get('binding_ref')] = subject
    for person, subjects in person_subjects.items():
        if len(subjects) == 1: substitutions[person] = next(iter(subjects))
    next_subject_number = len(definitions) + 1
    # A single group image can represent multiple real people; keep the
    # identity in each textual binding instead of collapsing their actions.
    if authored.get('response_contract') == 'R52_VIDEO_PROMPT_RESPONSE_V2':
        shared_subjects={f'<Subject {index}>' for index,item in enumerate(images,1) if item.get('shared_group_image') is True}
        for subject in {s for values in person_subjects.values() for s in values}:
            members=[ref for ref,values in person_subjects.items() if subject in values]
            if len(members)<2 and subject not in shared_subjects:continue
            for ref in members:
                named=subject+' — '+labels[ref]
                if len(person_subjects[ref])==1:substitutions[ref]=named
                for binding in bindings:
                    if binding.get('person_ref')==ref and substitutions.get(binding.get('binding_ref'))==subject:
                        substitutions[binding['binding_ref']]=named
        for index,item in enumerate(images,1):
            subject=f'<Subject {index}>'
            for member in item.get('group_member_descriptions') or []:
                ref=member.get('binding_ref');description=clean_group_description(member.get('description'))
                binding=next((b for b in bindings if b.get('binding_ref')==ref),None)
                if binding and ref in (item.get('matching_binding_refs') or []) and isinstance(description,str) and description.strip():
                    definitions.append(f'{subject} — {labels.get(binding.get("person_ref"), "person")}: {description.strip()}. This description identifies the member in the reference image only; it does not authorize extra actions or events. Perform story actions only as specified by the locked directing plan.')
    # LOOK names are catalog metadata, not spoken identities. Replace only an
    # unambiguous full name that is not itself a person's name. Never touch
    # source dialogue: the mapper is applied to descriptive fields only.
    look_names = {}
    for index, item in enumerate(images, 1):
        name = item.get('name')
        if item.get('asset_type') == 'LOOK' and isinstance(name, str) and name.strip():
            look_names.setdefault(name.strip(), []).append((index, item))
    for name, matches in look_names.items():
        if len(matches) == 1 and name not in person_names.values() and not matches[0][1].get('shared_group_image'):
            substitutions.setdefault(name, f'<Subject {matches[0][0]}>')
    # Replace only distinct, sufficiently specific full location/prop names.
    # Short labels and names shared with people or other assets are ambiguous.
    asset_names = {}
    for index, item in enumerate(images, 1):
        name = item.get('name')
        if isinstance(name, str) and name.strip(): asset_names.setdefault(name.strip(), []).append((index,item))
    for name, matches in asset_names.items():
        if (len(name) >= 4 and len(matches) == 1 and name not in person_names.values()
                and matches[0][1].get('asset_type') in ('LOCATION','PROP')):
            substitutions.setdefault(name, f'<Subject {matches[0][0]}>')
    # Different speakers in a shared picture need separate visual subjects.
    # The picture ordinal stays unchanged.
    audible_people = {_speaker(line) for line in wire.get('dialogue', [])
                      if line.get('delivery') != 'visual_only'}
    addressed_people=list(dict.fromkeys(line.get('addressee_ref') for line in wire.get('dialogue',[]) if line.get('addressee_ref') is not None))
    for index, item in enumerate(images, 1):
        matched = [b for b in bindings if b.get('binding_ref') in (item.get('matching_binding_refs') or [])
                   and b.get('person_ref')]
        members = list(dict.fromkeys(b['person_ref'] for b in matched))
        if len(members) < 2 or not (performance.get('distinct_group_members')
                                  or (audible_people | set(addressed_people)).intersection(members)):
            continue
        picture = item.get('tag') or f'<Picture {index}>'
        descriptions = {row.get('binding_ref'): clean_group_description(row.get('description')) for row in item.get('group_member_descriptions') or []}
        for member in members:
            member_bindings = [b['binding_ref'] for b in matched if b['person_ref'] == member]
            subject = f'<Subject {next_subject_number}>'
            next_subject_number += 1
            details = list(dict.fromkeys(descriptions[b] for b in member_bindings if descriptions.get(b)))
            identity = (performance.get('distinct_group_members') or {}).get(member)
            if identity:
                definitions.append(f'{subject} is {_without_dialogue(identity)} in {picture}.')
            else:
                definitions.append(f'{subject} is {labels[member]} in {picture}.' + (' ' + ' '.join(details) if details else ''))
            if len(person_subjects.get(member, ())) == 1:
                substitutions[member] = subject
            for binding in member_bindings:
                substitutions[binding] = subject
    offscreen_recipients = {}
    for person in addressed_people:
        if person not in refs:raise ValueError('对白对象不在已锁定人物目录：'+str(person))
        subjects=person_subjects.get(person,set())
        if len(subjects)>1:
            # Outfit and form changes are resolved from the speaking shot.
            continue
        if not subjects:
            name=person_names.get(person)
            if not isinstance(name,str) or not name.strip():raise ValueError('画外对白对象缺少可确认的身份：'+str(person))
            subject=f'<Subject {next_subject_number}>';next_subject_number+=1
            role = OFF_CAMERA_SPEAKER if person in audible_people else OFF_CAMERA_LISTENER
            definitions.append(f'{subject} is the source character {labels[person]}, {role}')
            substitutions[person]=subject
        if not str(substitutions.get(person,'')).startswith('<Subject '):raise ValueError('对白对象无法映射到唯一身份：'+str(person))
    # Resolve names only after group pictures have been split into individual
    # subjects; an unsplit shared picture does not prove individual identity.
    shared_subjects = {f'<Subject {index}>' for index, item in enumerate(images, 1) if item.get('shared_group_image') is True}
    for person, subjects in person_subjects.items():
        name = person_names.get(person)
        target = substitutions.get(person)
        ambiguous_name = (isinstance(name, str) and (len(name) < 2 or
                          (re.fullmatch(r'[A-Za-z]+', name) and (len(name) < 4 or
                           name.casefold() in {'will','mark','jack','rose','grace','hope','faith','summer','autumn','hunter','stone','king','bill'}))))
        if (name and not ambiguous_name and name_counts.get(name) == 1 and len(subjects) == 1 and target
                and target not in shared_subjects
                and sum(substitutions.get(other) == target for other in person_subjects) == 1):
            substitutions.setdefault(name, target)
        # Only unique, explicit asset aliases may identify a pictured person.
        # Never rewrite the locked dialogue, and never use an ambiguous alias.
        if (len(subjects) == 1 and target and target not in shared_subjects
                and sum(substitutions.get(other) == target for other in person_subjects) == 1):
            for alias in person_aliases.get(person, []):
                ambiguous = (len(alias) < 4 or alias.casefold() in {'will','mark','jack','rose','grace','hope','faith','summer','autumn','hunter','stone','king','bill'})
                if not ambiguous and len(alias_owners.get(alias, ())) == 1 and alias not in asset_names:
                    substitutions.setdefault(alias, target)
    from .storyboard_source_bindings import binding_mentions, OFFSCREEN
    offscreen_refs = set()
    for shot in segment.get('shots', []):
        _, mentioned = binding_mentions(shot.get('director_plan'))
        offscreen_refs.update(mentioned)
    offscreen_subjects = {}
    by_binding = {b.get('binding_ref'): b for b in bindings}
    for ref in sorted(offscreen_refs):
        person = (by_binding.get(ref) or {}).get('person_ref') or (ref if ref in person_names else None)
        if not person or not person_names.get(person):
            raise ValueError('画外人物缺少锁定身份：'+ref)
        subject = substitutions.get(person)
        if not subject or not subject.startswith('<Subject '):
            subject = f'<Subject {next_subject_number}>'; next_subject_number += 1
            role = OFF_CAMERA_SPEAKER if person in audible_people else OFF_CAMERA_MENTION
            definitions.append(f'{subject} is the source character {labels[person]}, {role}')
            substitutions[person] = subject
        offscreen_subjects[ref] = subject
    plain_mapper = _mapper(substitutions)
    incomplete_offscreen = re.compile(r'OFFSCREEN\(([A-Za-z0-9_]+)(?=\s*[,;.!?]|\s*$)')
    def mapper(value):
        def offscreen(match):
            ref = match.group(1)
            if ref not in offscreen_subjects:
                raise ValueError('提示词包含未锁定的画外人物：'+ref)
            return 'off-screen '+offscreen_subjects[ref]
        value = OFFSCREEN.sub(offscreen, str(value or ''))
        # Old expanded prose can omit the closing parenthesis. Only recover
        # identities already issued in the locked directing plan.
        return plain_mapper(incomplete_offscreen.sub(
            lambda m: offscreen(m) if m[1] in offscreen_subjects else m[0], value))

    binding_token = re.compile(r'(?<![A-Za-z0-9_])BIND_[A-Za-z0-9_]+')
    technical_issues = []
    def optional_text(value, allowed, field):
        value = str(value or '')
        invalid = sorted(ref for ref in set(binding_token.findall(value))
                         if ref not in allowed or not substitutions.get(ref))
        if invalid:
            technical_issues.append({'code':'UNKNOWN_OPTIONAL_BINDING','field':field,'unknown_bindings':invalid})
            return 'N/A'
        if authored.get('response_contract') == 'R52_VIDEO_PROMPT_RESPONSE_V2':
            from .storyboard_expansion import _optional_conflict, _SUMMARY_FALLBACK
            reason = _optional_conflict(value, field)
            if reason:
                technical_issues.append({'code':'CONFLICTING_OPTIONAL_PROSE','field':field,'reason':reason})
                return _SUMMARY_FALLBACK if field == 'summary' else 'N/A'
        return value
    segment_bindings = {v.get('binding_ref') for shot in segment.get('shots', []) for v in shot.get('visible_characters', []) if v.get('binding_ref')}
    audio_tags = {}
    for row in wire.get('audio_directory', []):
        key = (row.get('speaker_ref'), row.get('stage_id'))
        if key in audio_tags and audio_tags[key] != row.get('tag'):
            raise ValueError('同一说话人音频绑定存在冲突，请核对音频目录。')
        audio_tags[key] = row.get('tag')
    all_lines = wire.get('dialogue', [])
    audible_total = sum(line.get('delivery')!='visual_only' for line in all_lines)
    voice_rows = wire.get('dialogue_voice_directory', [])
    lines = iter(enumerate(all_lines)); voices = iter(voice_rows); rendered_count = 0
    cut_links, continuous_voices = dialogue_continuity(segment.get('shots', []), all_lines, voice_rows)
    cut_subjects = {}
    binding_people = {b.get('binding_ref'): b.get('person_ref') for b in bindings}
    project_language = wire.get('dialogue_language')
    has_voice_details = 'dialogue_voice_directory' in wire
    speaker_tags = {ref: f'(S{i})' for ref, i in speaker_numbers(all_lines).items()}
    voice_subjects = {}
    used_audio = {}
    reference_appearances = {}
    from .shot_sound_rules import split_execution, sound_row, location_mix, overlaps_voice, scoped_cue
    _, bed, local_cues = location_mix(wire)
    shots = []
    for index, shot in enumerate(segment.get('shots', []), 1):
        shot_bindings = {v.get('binding_ref') for v in shot.get('visible_characters', []) if v.get('binding_ref')}
        plan_visible, plan_offscreen = binding_mentions(shot.get('director_plan'))
        if plan_offscreen & shot_bindings:
            raise ValueError('同一镜头的画外人物不能同时出镜。')
        invalid_plan = [ref for ref in plan_visible
                        if ref not in shot_bindings or not substitutions.get(ref)]
        if invalid_plan:
            raise ValueError('锁定导演计划包含无法映射到本镜头的绑定：' + ', '.join(sorted(invalid_plan)))
        saved_lines = []
        for source_line in shot.get('dialogue', []):
            try: line_index, line = next(lines)
            except StopIteration: raise ValueError('Compiled dialogue is missing a saved shot line')
            for key in ('turn_ref', 'part_start', 'part_end', 'start', 'end', 'speaker_ref','addressee_ref'):
                if key in source_line and source_line[key] != line.get(key):
                    raise ValueError('Compiled dialogue speaker, timing or source range differs from saved shot')
            voice = next(voices, None)
            if has_voice_details and (not voice or voice.get('speaker_ref') != line.get('speaker_ref') or voice.get('turn_ref') != line.get('turn_ref')):
                raise ValueError('Compiled voice identity differs from its saved dialogue')
            saved_lines.append((line_index, line, voice or {}))
        header = f'[Shot {index}]'
        if index > 1 and shot.get('start') is not None:
            header += f" At {_cut_timestamp(shot['start'])},"
        rendered = [header]
        location_cue = ""
        overlapping_speech = overlaps_voice(shot, all_lines)
        silent_shot = not overlapping_speech and not any(line.get('text') and line.get('delivery') != 'visual_only' for _, line, _ in saved_lines)
        if silent_shot:
            rendered.append(SILENT_SHOT)
        if shot.get('shot_scale'):
            from .video_english_metadata import framing
            rendered.append('Framing: ' + _without_dialogue(framing(str(shot['shot_scale']))))
        source_mouth_actions=(wire.get('source_actions') or {}).get(str(index), ())
        def visual_prose(value):
            motion = clean_motion_prose(mapper(value), source_mouth_actions, silent_shot=silent_shot)
            return preserve_shot(_wardrobe_prose(wire, index, motion))
        if authored.get('response_contract') == 'R52_VIDEO_PROMPT_RESPONSE_V3':
            # Full faithful English execution is required by the new expansion
            # contract; older optional refinements must never enter this branch.
            from .storyboard_expansion import validate_translation
            from . import shot_text_literals
            owned=authored.get('shot_authority_contract')==shot_text_literals.CONTRACT
            direction=shot.get('video_direction')
            problems = validate_translation(direction, shot, inherited_scope=owned)
            if problems:
                raise ValueError('英文执行提示词与锁定分镜的结构不符：' + ', '.join(problems))
            direction,location_cue = split_execution(direction)
            if owned:
                direction,physical=shot_text_literals.render(visual_prose(direction),authored.get('shot_text_directory',{}).get(str(index),[]))
                if cinematic and index > 1 and shot.get('scene_ref') and shot['scene_ref']==segment['shots'][index-2].get('scene_ref') and not LIGHT_BREAK.search(shot.get('director_plan') or ''):
                    prev=segment['shots'][index-2].get('video_direction','').partition(',')[0].lower()
                    if prev in ('day','night') and direction.lower().startswith(prev+','):
                        direction += ' Match skin exposure, practical light direction and white balance across this cut.'
                rendered.append('Execution: ' + direction)
                if physical:rendered.append(physical)
            else:
                rendered.append('Execution: ' + visual_prose(direction))
        elif authored.get('response_contract') == 'R52_VIDEO_PROMPT_RESPONSE_V2':
            plan = visual_prose(_legacy_visual_plan(shot.get('director_plan') or '', saved_lines))
            extra = visual_prose(optional_text(shot.get('video_direction'),shot_bindings,'video_direction')).strip()
            execution = 'Execution: ' + plan
            if extra and extra.casefold() not in ('n/a', 'na'):
                execution += '\nSupplementary expression: ' + extra
            rendered.append(execution)
        else:
            if shot.get('director_plan'):
                rendered.append('Locked directing plan, authoritative for action, positions, framing and camera movement: ' + visual_prose(_legacy_visual_plan(shot['director_plan'], saved_lines)))
            if shot.get('video_direction'):
                rendered.append('Execution detail, without changing the locked plan: ' + visual_prose(shot['video_direction']))
        wardrobe_refs = (wire.get('navy_wardrobe_shots') or {}).get(str(index))
        wardrobe_row = (
            navy_shot_instruction([substitutions[ref] for ref in wardrobe_refs if ref in substitutions])
            if wardrobe_refs is not None else None
        )
        wardrobe_rows = [wardrobe_row] if wardrobe_row else []
        wardrobe_rows.extend(world_shot_instructions(
            (wire.get('local_attire_shots') or {}).get(str(index), {}),substitutions,
            (wire.get('local_attire_periods') or {}).get(str(index))))
        rendered.extend(wardrobe_rows)
        visual = [substitutions.get(v.get('binding_ref')) for v in shot.get('visible_characters', [])]
        visual += [substitutions.get(shot.get('scene_ref'))] + [substitutions.get(x) for x in shot.get('prop_refs', [])]
        visual = list(dict.fromkeys(x for x in visual if x))
        for subject in visual:
            if subject.startswith('<Subject '):
                reference_appearances.setdefault(subject, []).append(index)
        if visual: rendered.append('Visible references: ' + ', '.join(_without_dialogue(x) for x in visual) + '.')
        visible_people = {}
        for visible in shot.get('visible_characters', []):
            ref = visible.get('binding_ref')
            person = binding_people.get(ref)
            subject = substitutions.get(ref)
            if person and subject and subject.startswith('<Subject '):
                visible_people.setdefault(person, set()).add(subject)
        location_cue = scoped_cue(location_cue, local_cues.get(index, ()))
        sound = sound_row(visual_prose(location_cue) if location_cue else '', not silent_shot)
        rendered.append(sound)
        speech_start = len(rendered)
        for line_index, line, voice in saved_lines:
            timed = 'start' in line and 'end' in line
            time_range = f"{_timestamp(line['start'])}–{_timestamp(line['end'])}" if timed else ''
            visual_at = time_range + ': ' if timed else ''
            if line.get('delivery')=='visual_only':
                if line.get('ambiguous_visual') is not True:raise ValueError('Visual-only presentation lacks a source ambiguity marker')
                rendered.append(f"{visual_at}Source-required in-scene device or recorded visual content, not spoken: {_without_dialogue(str(line.get('text') or ''))}")
                continue
            if line.get('delivery')=='visual_and_audio':
                if line.get('ambiguous_visual') is not True:raise ValueError('Visual/audio presentation lacks a source ambiguity marker')
                rendered.append(f"{visual_at}Show the source-required words from the dialogue tag on their physical in-scene carrier while they are spoken once.")
            speaker = _speaker(line); name = labels.get(speaker) or 'the source speaker'
            tag = speaker_tags.get(speaker, '')
            effective = _speech_mode(line)
            targets = visible_people.get(speaker, set())
            on_screen = effective == 'spoken' and len(targets) == 1
            # A collective line has one voice tag and several visible mouths.
            # Only an explicit, shot-local assignment may unlock those mouths.
            chorus = (performance.get('visible_chorus') or {}).get(line.get('turn_ref'))
            if chorus:
                if (effective != 'spoken' or not str(speaker).startswith('SPK_')
                        or not isinstance(chorus, list) or len(set(chorus)) != len(chorus)
                        or any(len(visible_people.get(ref, ())) != 1 for ref in chorus)
                        or line.get('addressee_ref') in chorus):
                    raise ValueError('齐声对白的成员必须逐一对应当镜入画人物，且与听者分开。')
                on_screen = True
            target = next(iter(targets)) if len(targets) == 1 else substitutions.get(speaker)
            if target and not target.startswith('<Subject '):
                target = None
            cuts = cut_links.get(line_index, {})
            if not target and 'in' in cuts:
                target = cut_subjects.get(cuts['in'])
            if target and cuts:
                cut_subjects[line_index] = target
            actor = _without_dialogue(target or name)
            if tag and target and not chorus:
                voice_subjects.setdefault(tag, {})[actor] = None
            if chorus:
                actor = ' and '.join(next(iter(visible_people[ref])) for ref in chorus)
                if len(chorus) == 1:
                    actor = 'The members of ' + actor
                action = 'speak in unison'
            elif on_screen:
                action = 'says'
            elif effective in ('internal', 'voice_over', 'voiceover', 'narration'):
                action = 'says in an off-screen voiceover'
                if effective == 'internal':
                    action += ' as an internal voice'
            elif effective == 'spoken' and not target and not cuts:
                action = 'is heard without assigning the voice to a visible mouth'
            else:
                action = 'says from off-screen'
            recipient=line.get('addressee_ref')
            if line.get('source_listener_group'):
                action += ' to the assembled group'
            elif recipient is not None:
                recipients = visible_people.get(recipient, set())
                if len(recipients) > 1:
                    raise ValueError('同一镜头内对白对象映射到多个视觉身份：'+str(recipient))
                if recipients:
                    recipient_subject = next(iter(recipients))
                elif len(person_subjects.get(recipient, ())) > 1:
                    recipient_subject = offscreen_recipients.get(recipient)
                    if recipient_subject is None:
                        recipient_subject = f'<Subject {next_subject_number}>'
                        next_subject_number += 1
                        role = OFF_CAMERA_SPEAKER if recipient in audible_people else OFF_CAMERA_LISTENER
                        definitions.append(f'{recipient_subject} is the source character {labels[recipient]}, {role}')
                        offscreen_recipients[recipient] = recipient_subject
                else:
                    recipient_subject = substitutions[recipient]
                action += ' to '+recipient_subject
            continuous_voice = continuous_voices.get(line_index, voice)
            age = continuous_voice.get('stage_id', 'unknown'); gender = continuous_voice.get('gender', 'unknown')
            audio = audio_tags.get((speaker, None)) or audio_tags.get((speaker, age))
            text = str(line.get('text') or '')
            chinese_dialogue = project_language == 'zh' or (
                project_language != 'en' and re.search(r'[\u3400-\u9fff]', text))
            accent = ACCENT_DIRECTIONS.get(accents.get(speaker)) if chinese_dialogue else None
            if accent:
                action += ', ' + accent
            if audio:
                owner = (speaker, actor, tag)
                if audio in used_audio and used_audio[audio][0] != speaker:
                    raise ValueError('同一参考音频标签绑定到不同说话人，请核对音频目录。')
                used_audio.setdefault(audio, owner)
                qualities = 'voice timbre' if accent else 'accent and voice timbre'
                action += f', using the {qualities} referenced from <{audio}>'
            else:
                age = continuous_voice.get('synthesis_stage', age)
                voice_instruction = _SYNTHETIC_VOICE
                if chinese_dialogue and not accent:
                    voice_instruction += STANDARD_MANDARIN
                qualities = ', '.join(filter(None, (_VOICE_AGE_BANDS.get(age),
                                                      gender if gender in ('male', 'female') else None)))
                if qualities: voice_instruction += f' ({qualities})'
                if chorus:
                    voice_instruction = 'Use the indicated voices in unison'
                    if chinese_dialogue and not accent:
                        voice_instruction += STANDARD_MANDARIN
                    if continuous_voice.get('ensemble') == 'mixed':
                        qualities = ', '.join(filter(None, (_VOICE_AGE_BANDS.get(age), 'male and female voices')))
                    if qualities:
                        voice_instruction += f' ({qualities})'
                elif gender not in ('male', 'female'):
                    if target and any(b.get('person_ref') == speaker for b in bindings):
                        voice_instruction += f'. Match the timbre to the speaking character {target} and carry it through reaction shots'
                    else:
                        voice_instruction += '. Keep a distinct, consistent neutral timbre for this speaker across shots, independent of listeners'
            rendered_count += 1
            cutoff = ' <cutoff>' if (rendered_count == audible_total and line.get('_continues_after')
                                     and not _COMPLETE_SENTENCE_END.search(text)) else ''
            if performance.get('scripted_sound_only') and text.endswith(('，', '、', '；', '……', '：')):
                cutoff = ''
            if DIALOGUE_TAG.search(text) or _CONTINUATION_TAG.search(text):
                raise ValueError('Source dialogue contains reserved speech markup')
            language = '[Chinese] ' if chinese_dialogue else '[English] '
            # The linked ranges and the same-speaker instruction carry speech across a direct cut.
            lead = ''
            tail = '' if 'out' in cuts else cutoff
            speech_at = f"At {time_range}, " if timed else ''
            if line.get('turn_ref') in (wire.get('brisk_turns') or ()):
                speech_at += 'For this line only, pick up the pace slightly with clear, complete words. '
            rendered.append(speech_at +
                            f"{actor} {tag} {action}: {lead}<d>{language}{text}</d>{tail}." +
                            (f" Voice: {_without_dialogue(voice_instruction)}." if not audio else ''))
            if chorus:
                rendered.append('The indicated people speak together once, with synchronized lip movement.')
            elif on_screen:
                rendered.append(actor + (' lip-syncs when visible.' if compact else _VISIBLE_SPEECH))
            if cutoff:
                rendered.append(_CUTOFF_END)
            if cuts:
                rendered.append(f'{actor} {tag} stays audible in the same voice across the cut.')
            # A source-established concurrent speaker still speaks their own line.
            speaking = set(chorus) if chorus else ({speaker} if on_screen else set())
            if timed:
                speaking.update(_speaker(other) for _, other, _ in saved_lines
                                if _speech_mode(other) == 'spoken' and other.get('delivery') != 'visual_only'
                                and len(visible_people.get(_speaker(other), ())) == 1
                                and (other.get('start') or 0) < (line.get('end') or 0)
                                and (other.get('end') or 0) > (line.get('start') or 0))
            listeners = sorted({subject for person, subjects in visible_people.items()
                                if person not in speaking for subject in subjects})
            if on_screen and compact:
                if listeners:
                    rendered.append('Silent reaction, lips closed: ' + ', '.join(listeners) + '.')
            elif on_screen:
                if listeners:
                    rendered.append('During this line, ' + ', '.join(listeners) +
                                    ' react with lips closed; every other visible person also stays silent and never lip-syncs the speaker.')
                else:
                    rendered.append('Every other visible person keeps their lips closed and never lip-syncs the speaker.')
            else:
                named = (' Including ' + ', '.join(listeners) + '.') if listeners else ''
                if effective == 'internal':
                    rendered.append('Use the character’s own voice as unheard inner thought.')
                    if cinematic:
                        rendered.append('Unheard inner voice only. Preserve the planned crop. No one mouths or reacts to these words. Keep any separate simultaneous scripted speech in sync.')
                        if speaking:
                            continue
                rendered.append('During this voice-only line, every visible person keeps lips closed throughout the words; no visible lip-sync.' + named)
        if shot_speech is not None and (len(rendered) > speech_start or silent_shot or wardrobe_rows):
            visual_overrides = wardrobe_rows
            shot_speech[index] = ([rendered[1]] if silent_shot else []) + visual_overrides + rendered[speech_start:]
        shots.append('\n'.join(rendered))
    if next(lines, None) is not None: raise ValueError('Compiled dialogue contains an extra line outside saved shots')
    if next(voices, None) is not None: raise ValueError('Compiled voice directory contains an extra line')
    details = segment_constraints(wire) + shots
    if isinstance(segment.get('end_state'), dict) and authored.get('response_contract') != 'R52_VIDEO_PROMPT_RESPONSE_V3':
        state = dict(segment['end_state'])
        visible_refs = {binding_people.get(v.get('binding_ref')) for shot in segment.get('shots', []) for v in shot.get('visible_characters', [])}
        prop_refs = {ref for shot in segment.get('shots', []) for ref in shot.get('prop_refs', [])}
        for key, ref_key, allowed in (('person_states','person_ref',visible_refs), ('prop_states','prop_ref',prop_refs)):
            if isinstance(state.get(key), list):
                state[key] = [row for row in state[key] if isinstance(row, dict) and row.get(ref_key) in allowed]
        details.append('End state (continuity): ' + _describe(state, mapper))
    summary = mapper(optional_text(authored.get('summary'),segment_bindings,'summary'))
    sound = mapper(optional_text(bed or authored.get('overall_soundscape') or 'N/A',segment_bindings,'overall_soundscape'))
    if not audible_total:
        summary = clean_motion_prose(summary, silent_shot=True)
        sound = clean_motion_prose(sound, silent_shot=True)
    from .shot_sound_rules import recording_rule
    sound += '\n' + recording_rule(wire) + '\n' + video_constraints.MUSIC
    # Voice ordinals follow speaking order. They must never be interpreted
    # as picture ordinals, even when a silent listener has the first image.
    if len(voice_subjects) > 1 or any(list(targets) != [f'<Subject {tag[2:-1]}>']
                                      for tag, targets in voice_subjects.items()):
        for tag, targets in voice_subjects.items():
            if len(targets) == 1:
                definitions.append(f'Voice owner {tag} = {next(iter(targets))}.')
            else:
                definitions.append(f'Voice owner {tag} = ' + ' and '.join(targets) +
                                   ', the same person in different shots. Use the appearance in each shot.')
    for audio, (speaker, actor, tag) in used_audio.items():
        qualities = 'voice timbre' if accents.get(speaker) in ACCENT_DIRECTIONS else 'accent and voice timbre'
        definitions.append(f'<{audio}> is the {qualities} reference for {actor} {tag}.')
    retention = mapper(optional_text(authored.get('retention_analysis'),segment_bindings,'retention_analysis'))
    if not retention:
        rows = [subject + ' (appears in ' + ', '.join(f'[Shot {n}]' for n in indices) +
                '): fully_preserved - retain its referenced identity or spatial layout; use the locked lighting and action.'
                for subject, indices in reference_appearances.items()]
        retention = '\n'.join(rows) or 'N/A'
    fields = {'subject_definitions': mapper('\n'.join(definitions)) or 'No visual reference subjects.',
             'summary': summary,
            'retention_analysis': retention,
            'detailed_description': '\n\n'.join(details),
            'overall_soundscape': sound, 'non_diegetic_music': 'N/A'}
    from .edit_transitions import direct_cuts
    for key in ('summary','detailed_description','retention_analysis'):
        fields[key]=direct_cuts(fields[key])
    if any(binding_token.search(re.sub(r'<d>.*?</d>', '', value, flags=re.S)) for value in fields.values()):
        raise ValueError('视频提示词含未解析的角色绑定，请核对锁定分镜。')
    if technical_issues: fields['_technical_issues'] = technical_issues
    return fields


def _redundant_manual_speech(wire):
    """Exact standalone speaker-labelled rows proved by the frozen ledger."""
    lines = [line for line in wire.get('dialogue', [])
             if line.get('text') and line.get('delivery') != 'visual_only' and _speaker(line)]
    order = list(dict.fromkeys(_speaker(line) for line in lines))
    owners = {}
    def add(label, person):
        if label and person: owners.setdefault(label, set()).add(person)
    for row in wire.get('person_directory', []): add(row.get('name'), row.get('person_ref'))
    for row in wire.get('speaker_directory', []): add(row.get('name'), row.get('speaker_ref'))
    for index, person in enumerate(order, 1): add('S' + str(index), person); add('(S' + str(index) + ')', person)
    bindings = wire.get('visual_binding_directory') or []
    subjects = {}
    for index, item in enumerate(wire.get('image_directory') or [], 1):
        if item.get('shared_group_image'): continue
        for b in bindings:
            if b.get('binding_ref') in (item.get('matching_binding_refs') or []) and b.get('person_ref'):
                subjects.setdefault(b['person_ref'], set()).add(f'<Subject {index}>')
    offset = len(wire.get('image_directory') or [])+len(wire.get('text_only_props') or {})
    for index, item in enumerate(wire.get('text_only_people') or [], offset + 1):
        if item.get('person_ref'): subjects.setdefault(item['person_ref'], set()).add(f'<Subject {index}>')
    for person, values in subjects.items():
        if len(values) == 1:
            add(next(iter(values)), person)
    return {(label, str(line['text'])) for line in lines for label, people in owners.items()
            if len(people) == 1 and _speaker(line) in people}


def _wardrobe_prose(wire, shot, motion):
    if str(shot) in (wire.get('navy_wardrobe_shots') or {}):
        return navy_visual_prose(motion)
    local = (wire.get('local_attire_shots') or {}).get(str(shot))
    if local:
        return world_visual_prose(motion, local)
    if not wire.get('wardrobe_scoped') or wire.get('civilian_role_present'):
        return civilian_visual_prose(motion)
    return motion


def compile_manual_prompt(prompt, wire, fields, shot_speech):
    """Keep manual visual prose and only the exact frozen speech rows."""
    from .uniform_visual_rules import refresh_service_lines, PROP_ON_OBJECT_ONLY
    if wire.get('local_attire_shots') or wire.get('navy_wardrobe_shots'):
        prompt = refresh_service_lines(prompt)
    prompt = refresh_sound_rules(prompt, wire)
    expected = {}
    definition = re.compile(r'^\s*(<Subject\s+\d+>)\s+is\s+(.+?)(?:,?\s+(?:from|in)\s+)(<Picture\s+\d+>)', re.I)
    for row in fields.get('subject_definitions', '').splitlines():
        match = definition.search(row)
        if match: expected[match.group(1).lower()] = match.group(3).lower()
    for row in prompt.splitlines():
        match = definition.search(row)
        if match and match.group(1).lower() in expected and expected[match.group(1).lower()] != match.group(3).lower():
            raise ValueError('手工提示词中的 Subject 与 Picture 绑定冲突，请核对后再提交。')
    from .shot_sound_rules import recording_rule
    rules = segment_constraints(wire) + [recording_rule(wire), video_constraints.MUSIC]
    if not wire.get('wardrobe_scoped') and CIVILIAN_VIDEO not in rules and any(
            shot_has_uniform_role({'video_direction': row}, civilian=True) or civilian_visual_prose(row) != row
            for row in prompt.splitlines() if row.startswith('Execution:') and not _DIALOGUE_PAIR.search(row)):
        rules = [rule for rule in rules if rule != VIDEO_EN] + [CIVILIAN_VIDEO]
    # A saved manual shot scope can deliberately stop before the next beat
    # of the same source paragraph. Keep that visual boundary in the effective prompt.
    scoped_beats = any(row.startswith('Silent visual evidence in story order: ') for row in prompt.splitlines())
    if scoped_beats:
        rules = [rule for rule in rules if not rule.startswith('Silent on-screen action continuity (visual evidence only):')]
    # For legacy clips without an integrated translation, an editor can replace
    # the original per-shot staging in place. All other source rules remain.
    scoped_voice = bool(wire.get('speaker_accents') or wire.get('voice_source_staging'))
    old_staging = set(segment_constraints({**wire, 'speaker_accents': {}, 'voice_source_staging': False})) if scoped_voice else set()
    for i, rule in enumerate(rules):
        if re.match(r'^Shot [1-9]\d*, (?:required source action and outcome|in-world screen action from the script)', rule):
            header = rule.partition(': ')[0] + ': '
            entries = [row for row in prompt.splitlines() if row.startswith(header)]
            if len(entries) == 1 and entries[0] not in old_staging and entries[0][len(header):].strip():
                rules[i] = entries[0]
    from .prompt_compaction import compact_prompt
    legacy = _legacy_segment_constraints(wire)
    annotations = set(rules) | set(legacy) | {compact_prompt(rule) for rule in legacy}
    annotations.update((CIVILIAN, CIVILIAN_VIDEO, VIDEO_EN, PLAIN_SERVICE, PROP_MARKS_AND_WRITING_EN, PROP_ON_OBJECT_ONLY, LEGACY_LOCATION_GUIDANCE, *RETIRED_VIDEO_RULES))
    annotations.update(RETIRED_SILENCE_EXAMPLES)
    annotations.update(('No speech, narration or unintelligible chatter in this shot. Visible mouths remain closed for speech.',
                        'No speech, narration or unintelligible chatter in this segment. Visible mouths remain closed for speech.'))
    annotations.update(old_staging)
    if 'english_visual_staging' in wire:
        annotations.update(segment_constraints({k:v for k,v in wire.items() if k != 'english_visual_staging'}))
    annotations.update(row for rows in shot_speech.values() for row in rows
                       if not _DIALOGUE_PAIR.search(row))
    for rows in shot_speech.values():
        for row in rows:
            if row.endswith(_VISIBLE_SPEECH):
                actor = row.removesuffix(_VISIBLE_SPEECH)
                annotations.add(actor + ' lip-syncs this line exactly.')
                annotations.add(f"For this spoken line, keep {actor}'s face clearly visible as the speaking focus; preserve the locked axis, actions and other people's silent reactions.")
    sections = {}
    prefix = []
    suffix = []
    section = prefix
    current_shot=None
    current_field = None
    field_headers = {f'{name}:' for name in FIELD_ORDER}
    silent_shots = {number for number, rows in shot_speech.items() if SILENT_SHOT in rows}
    silent_segment = bool(silent_shots) and len(silent_shots) == len(wire.get('segment', {}).get('shots', []))
    canonical_texts = {match.group(1) for rows in shot_speech.values() for row in rows
                       for match in re.finditer(r'<d>(?:\[Chinese\] |\[English\] )?(.*?)</d>', row, re.S)}
    redundant = {(label, text) for label, text in _redundant_manual_speech(wire) if text in canonical_texts}
    canonical_rows = {row for rows in shot_speech.values() for row in rows if _DIALOGUE_PAIR.search(row)}
    mandarin_voice = 'Voice: ' + _SYNTHETIC_VOICE + STANDARD_MANDARIN
    canonical_rows.update(row.replace(mandarin_voice, 'Voice: ' + _SYNTHETIC_VOICE)
                          for row in tuple(canonical_rows) if mandarin_voice in row)
    for row in prompt.splitlines():
        # A pasted generated definition must be rebuilt against the current approval.
        if (not sections and re.fullmatch(
                r'<Subject \d+> is (?:the character or group|one character shown across the views|the crowd style reference|the fixed group of \d+ distinct members) in <Picture \d+>; keep the face, hair and build\. [A-Za-z ,.\x27-]+', row)):
            continue
        if (row.strip().startswith(_RENDERED_CADENCE) or row.startswith(WORLD_SHOT_PREFIX)
                or (row.startswith(('Visible private guards only. They ', 'Opposing private guards only. They '))
                    and row.endswith(' Keep the same faces and clothing as they move.'))
                or (row.startswith(NAVY_SHOT_PREFIX) and 'the stated workwear takes priority over older clothes in references.' in row)):
            continue
        if (row in canonical_rows or _GENERATED_AUDIO_DEFINITION.match(row.strip())
                or re.match(r'^Voice owner \(S\d+\) = ', row.strip())
                or (scoped_voice and source_staging(row) == '' and row.strip())):
            continue
        if _DIALOGUE_PAIR.search(row):
            # Remove the speech container, never its neighbouring action prose.
            row = _manual_visual_remainder(row)
            # A bare speaker/timestamp/audio label has no independent action.
            if re.fullmatch(r'\s*(?:\d\d:\d\d(?:\.\d+)?\s*[–-]\s*\d\d:\d\d(?:\.\d+)?\s*:\s*)?(?:<Subject\s+\d+>|[\w\u3400-\u9fff]+)(?:\s*;\s*Audio\s+\d+)?\s*:\s*', row, re.I):
                continue
            if not row.strip():
                continue
        if re.fullmatch(r'<Audio \d+>: reference - (?:use voice quality only, without copying the recorded words|use voice timbre from this recording)\.',row.strip()):
            continue
        if re.search(r'<Audio\s+\d+>',_DIALOGUE_PAIR.sub('',row),re.I):
            raise ValueError('手工提示词不能另行指定参考录音。请在角色声音中更改绑定。')
        if any(row.strip() in (label + ':' + text, label + '：' + text,
                               label + ': ' + text, label + '：' + text)
               for label, text in redundant):
            continue
        match = re.match(r'^\[Shot (\d+)\](?:\s|$)', row)
        if row in field_headers:
            current_field = row
        if match:
            current_shot=int(match[1])
            section = sections.setdefault(current_shot, [])
            source_mouth_actions=(wire.get('source_actions') or {}).get(str(current_shot), ())
            section.append(preserve_shot(clean_motion_prose(_without_dialogue(row), source_mouth_actions,
                                                          silent_shot=current_shot in silent_shots)))
        elif sections and row in ('overall_soundscape:', 'non_diegetic_music:'):
            current_shot=None
            section = suffix
            section.append(row)
        elif row not in annotations:
            # Suppress retired renderer-only mouth annotations, while keeping
            # all other user-authored visual directions.
            if (row.startswith('During this line, ') and 'react with lips closed by default; allow only a specific source-required nonverbal mouth action' in row):
                continue
            if row.startswith('For this internal line, keep every visible mouth closed throughout the words.'):
                continue
            source_mouth_actions=(wire.get('source_actions') or {}).get(str(current_shot), ())
            silent = (current_shot in silent_shots if current_shot is not None else
                      silent_segment and current_field in ('summary:', 'overall_soundscape:'))
            motion = clean_motion_prose(_without_dialogue(row), source_mouth_actions, silent_shot=silent)
            if current_shot is not None and motion.startswith(('Execution:', 'Execution detail,', 'Supplementary expression:')):
                motion = _wardrobe_prose(wire, current_shot, motion)
            section.append(preserve_shot(motion) if current_shot is not None else motion)
    # Manual timing edits retain the sound for that shot. A pasted older
    # prompt can omit it. Do not duplicate a user-authored sound direction.
    for block in fields.get('detailed_description','').split('[Shot ')[1:]:
        key, _, text = block.partition(']')
        if not key.isdigit() or int(key) not in sections:
            continue
        local = sections[int(key)]
        if not any('Location sound:' in line for line in local):
            local.extend(line for line in text.splitlines() if line.startswith('Location sound:'))
    for shot, rows in shot_speech.items():
        sections.setdefault(shot, [f'[Shot {shot}]']).extend(rows)
    manual_definitions = {}
    for row in prefix:
        match = re.match(r'^\s*(<Subject\s+\d+>)\s+is\s+', row, re.I)
        if not match: continue
        subject = match.group(1).lower()
        if subject in manual_definitions:
            raise ValueError('手工提示词对同一 Subject 有多个定义，请核对后再提交。')
        if subject in expected and not definition.search(row):
            raise ValueError('手工提示词的 Subject 定义缺少明确 Picture 绑定，请核对后再提交。')
        manual_definitions[subject] = row
    missing_definitions = [row for row in fields.get('subject_definitions', '').splitlines()
                           if row.startswith('<Subject ') and row not in prefix
                           and (not re.match(r'^<Subject\s+\d+>', row, re.I)
                                or re.match(r'^<Subject\s+\d+>', row, re.I).group(0).lower() not in manual_definitions)]
    missing_definitions += [row for row in fields.get('subject_definitions', '').splitlines()
                            if _GENERATED_AUDIO_DEFINITION.match(row) or row.startswith('Voice owner (S')]
    if shot_speech and missing_definitions:
        prefix.extend(['', 'Locked subject bindings:', *missing_definitions, ''])
    prompt = '\n'.join(prefix + [row for shot in sorted(sections) for row in sections[shot]] + suffix).strip()
    from .edit_transitions import direct_cuts
    return direct_cuts(prompt + '\n\n' + '\n'.join(rules))


def render_fields(fields):
    return '\n\n'.join(f'{key}:\n{fields.get(key) or "N/A"}' for key in FIELD_ORDER)
