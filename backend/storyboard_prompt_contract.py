"""One generation procedure and a grammar example that does not split words.

This changes instructions only: no source, returned dialogue, time or schema edits.
"""
import re
from .dialogue_boundaries import INSTRUCTION, POLICY
from .directing_rules import NATURAL_TURN_PLANNING, STORYBOARD_FRAMING_RULES

SEGMENT_CLOCK = (
    'Use one clock for each ten-second segment. First choose increasing internal cut points between 0 and 10; '
    'the first shot is the only one that starts at 0, each next start equals the preceding end, and only the last shot ends at 10. '
    'Each dialogue start/end uses that same segment clock, inside its shot. For shots [0,4] and [4,10], '
    'a turn that begins 0.3 seconds after the second shot starts and ends 4.2 seconds after it starts must be [4.3,8.2]. '
    'Reset to zero only at a new segment. Never reset the dialogue clock for a new shot. If a nonfinal shot uses all ten seconds, '
    'repartition the segment or open another segment for the following action or speech. Finish each audible turn before '
    'the next starts. Allocate enough time for normal speech before placing cuts; move the cut or add a ten-second '
    'segment when the existing slots are too short. '
)

STRUCTURE = ('STRUCTURAL CONTRACT. The following field table is derived from response_format and defines output grammar; '
             'complete episode coverage is determined by the source and dialogue ledger.')
_GUIDE = re.compile(r'^SCHEMA-DERIVED OUTPUT GRAMMAR[^\n]*\n.*?'
                    r'^Before returning, check the real answer against this exact field tree:[^\n]*', re.M | re.S)


def field_guide(system, response_format, *, local=False):
    """Render once at the consuming boundary. Replace the old table on saved requests."""
    from .request_compaction import grammar_text
    found = _GUIDE.search(system)
    if not found and STRUCTURE not in system:
        return system
    table = grammar_text(response_format)
    if local:
        last = table.rindex('\nBefore returning, check')
        table = table[:last] + '\nThe field table defines nullable properties and issued alternatives. Arrays with maxItems=0 must be empty.\n' + table[last:]
    if found:
        return system[:found.start()] + table + system[found.end():]
    return system.replace(STRUCTURE, STRUCTURE + '\n\n' + table, 1)


ORDERED = ('2. IMMUTABLE ORDERED SOURCE TURNS. '+POLICY+': '
    'PLAN_EPISODE returns a complete new episode plan, not a verdict or delta. The projected roster contains locked episode assets, not a missing-asset list; select them without repeating whole-drama asset analysis. '
    'Read every source_unit through the last paragraph. Allocate source actions, speech, reactions and the ending in causal order, preserving simultaneous action and speech. A paragraph citation, summary or end_state alone does not perform an action: show its actual performer, movement, target and result in the relevant shot. Preserve silent actions, entrances, exits, prop transfers and explicitly visible physical reactions such as cold sweat, trembling or a change of complexion in the shot where they occur. Context and cast/time/place labels inform the shot, never become invented events or dialogue. '
    'required_dialogue holds each original sentence once. dialogue_continuation_order gives the complete required range and the next turn. Allocate consecutive exact ranges from offset 0, consume the entire current sentence before starting the next, and carry any remainder directly into the next shot or segment. Never move an unfinished phrase to the episode tail. The caller derives a per-turn continuation ledger and rejects missing, repeated or reordered ranges. '
    'Use whole_part for unsplit speech. Offsets are Unicode codepoints in the exact source text, including punctuation and spaces. For a split consider pause_candidate_offsets first, then another natural phrase boundary in safe_split_offsets when supplied. '
    + NATURAL_TURN_PLANNING +
    'Plan clear everyday conversational delivery unless the source establishes special emotion. Emotion can change pace, volume and pauses; do not force a low register, heavy breath or exaggerated stress. For English, estimate roughly two to three words per second for ordinary speech and inner voice, with audible pauses budgeted before choosing the cut. If speech or action does not fit, extend its window or add another ten-second segment at a natural boundary, never accelerate or omit it to meet a chosen count. Inner voice can continue over a second shot on a source-supported action or closed-mouth reaction. '
    + SEGMENT_CLOCK +
    'Visual-only inserts do not consume voice time. Reserve natural time for all required content first, then use spare tail time for the existing reaction or action settling; no mandatory silent tail, repeated action or invented filler. '
    'turn_ref owns text, speaker and source voice category. Return only the schema dialogue fields, not another copy of text or speaker identity. Keep addressee_ref across cuts, including listener reactions. Only an explicit change of direct address in the source starts a new part at the new vocative; update just its recipient, preserving the speaker and voice. Use null for a group or no definite individual recipient. Original internal/voice_over/off_screen speech never becomes mouth speech. Only source-marked ambiguous turns permit semantic presentation choices; visual_only cannot hide ordinary speech. '
    'Select the scene-locked look for visible characters. A carried, thrown, inspected or transferred garment remains a prop unless the source shows a clothing change; its action is retained without restating reference-image clothing appearance. Preserve the locked place, day/night and spatial axis across continuous shots. '
    'Before done=true, check the entire source and every continuation interval. For repair, resolve all supplied technical_issues together and return the required repair envelope. Nonempty source requires nonempty segments. Do not return another script copy or a prose checklist.\n')



def director_prose(system):
    """Translate the frozen video template once for both the planner and Agent."""
    system = re.sub(r'7\. API FIELDS AND H3 FULL-REFERENCE PRESENTATION\..*?(?=STRUCTURAL CONTRACT\.)',
        '7. LOCKED DIRECTOR PLAN. Return only the schema fields. For each shot director_plan is a detailed Chinese directing plan of source events, actor positions and actions, framing, intended camera movement, source-supported time and lighting, and necessary physical sound. Do not generate English video prompts, summary, retention_analysis or overall_soundscape. The caller locks this complete episode before a separate prompt expansion.\n', system, flags=re.S)
    system = system.replace("Every later shot's video_direction begins Cut to ... .", 'Keep shot transitions in the structured shot order.')
    system = system.replace('In video_direction, summary and retention_analysis identify', 'In director_plan identify')
    from .shot_sound_rules import DIRECTOR
    system += "\n" + DIRECTOR + "\n"
    system = system.replace('In summary, retention_analysis and overall_soundscape, use a visual binding only when selected by at least one shot in THIS segment.', '')
    system = system.replace('overall_soundscape may identify such voice sources by speaker_ref without selecting an image.', '')
    system = system.replace('video_direction', 'director_plan')
    system = system.replace('English director_plan', 'Chinese director_plan')
    system = system.replace('no second content-planning pass is assumed.', 'a later pass only expands the locked plan without making new story decisions.')
    system = system.replace('director_plan or prompt fields', 'director_plan')
    return system


def planning_rules(system):
    from .text_rules import STORYBOARD_RULES, normalize_storyboard_instruction
    return normalize_storyboard_instruction(system)+'\n保留原始剧情、原对白、顺序、说话归属和voice模式；逐段保留source对照。'+STORYBOARD_RULES


def preview(system):
    # The Agent writes native shots, not the provider's transient speech/cut aliases.
    return planning_rules(apply(director_prose(system),{},None)).replace(STRUCTURE,'')


def current_framing_rules(system):
    """Refresh the one shared cut and framing section in a storyboard request."""
    pattern = r'^STORYBOARD_FRAMING:[^\r\n]*'
    if re.search(pattern, system, re.M):
        return re.sub(pattern, lambda _: STORYBOARD_FRAMING_RULES, system, flags=re.M)
    return system + '\n' + STORYBOARD_FRAMING_RULES + '\n'


def current_spatial_rules(system):
    from .directing_rules import SPATIAL_PLANNING
    if re.search(r'^SPATIAL_CONTINUITY_PLAN_V1:[^\n]*', system, re.M):
        system = re.sub(r'^SPATIAL_CONTINUITY_PLAN_V1:[^\n]*', lambda _: SPATIAL_PLANNING.strip(), system, flags=re.M)
    elif SPATIAL_PLANNING not in system:
        system += SPATIAL_PLANNING
    return current_framing_rules(system)


def apply(system, payload, response_format):
    """Replace the existing section/example, never append a competing contract."""
    system = current_spatial_rules(system)
    if '2. IMMUTABLE ORDERED SOURCE TURNS.' not in system:
        return system
    system = re.sub(r'2\. IMMUTABLE ORDERED SOURCE TURNS\..*?(?=3\. )',
                    lambda _: ORDERED, system, count=1, flags=re.S)
    system = system.replace(INSTRUCTION, '')
    # Keep the schema field guide, but never supply an incomplete whole-answer
    # example with real source IDs and done=true. Normalize historical requests too.
    system = re.sub(r'BEGIN_EXAMPLE_ONLY_JSON\n.*?\nEND_EXAMPLE_ONLY_JSON', '', system, flags=re.S)
    system = re.sub(r'^EXAMPLE_ONLY[^\n]*\n?', '', system, flags=re.M)
    system = re.sub(r'^STRUCTURAL CONTRACT\.[^\n]*', STRUCTURE, system, flags=re.M)
    system = re.sub(r'The example below demonstrates grammar[^\n]*?(?= For your actual answer,)', '', system)
    system = system.replace('Nullable properties are explicitly null in the example; their non-null issued alternatives remain listed in the field table. Every available object-array shape is expanded; maxItems=0 arrays must be empty and their item fields are still listed above.',
        'The field table defines nullable properties and issued alternatives. Arrays with maxItems=0 must be empty.')
    system = system.replace('Return only the actual JSON answer, without this guide or its example.',
        'Return only the actual JSON answer, without this field guide.')
    if payload.get('task_mode') == 'REPAIR_EPISODE':
        system = system.replace('PLAN_EPISODE returns a complete new episode plan, not a verdict or delta.',
            'REPAIR_EPISODE returns a complete corrected episode, not a verdict or delta. The candidate is an unaccepted, possibly partial attempt; the full source and ordered turns define the required scope.')
    else:
        system = system.replace('REPAIR_EPISODE returns a complete corrected episode, not a verdict or delta. The candidate is an unaccepted, possibly partial attempt; the full source and ordered turns define the required scope.',
            'PLAN_EPISODE returns a complete new episode plan, not a verdict or delta.')
    from .shot_identity import POLICY as IDENTITY_POLICY, prepare as prepare_identity
    if payload.get('shot_identity_policy') == IDENTITY_POLICY:
        request = {'system':system, 'payload':payload}
        prepare_identity(request)
        system = request['system']
    return system
