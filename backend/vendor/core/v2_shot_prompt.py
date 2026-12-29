"""Render the video direction from the approved, timed V2 shot structure.

The Chinese storyboard is a viewing aid. The timed shots, reference visibility,
dialogue and ending state are the single source for the model-facing prompt.
Legacy segments continue to use their stored canonical_video_prompt.
"""
from __future__ import annotations

import re
from typing import Any
from storyboard_audio_policy import (audio_policy_version, DETAIL_RULE as AUDIO_DETAIL_RULE,
                                    detail_rule, V2_VERSION)


PROMPT_FORMAT_VERSION = 3
FRAMING_POLICY_VERSION = 1
H3_PROMPT_POLICY_VERSION = 1
REACTION_PROMPT_POLICY = 'SOURCE_DIALOGUE_REACTION_V1'
REACTION_PROMPT_FIELD = 'storyboard_reaction_prompt_policy'
REACTION_PROMPT_STATE = '_reaction_prompt_policy'
REACTION_FRAMING_RULE = (
    'Plan each ordinary video segment as 10 seconds with 2–3 motivated shots. '
    'This shot count and framing are generation guidance, not a local content rejection. '
    'For shots containing any person, use medium, medium close, close, close-up or other '
    'near-distance framing, including readable near two-shots and over-the-shoulder views. '
    'Wide, long, distant, panoramic or establishing views are allowed only for a genuinely '
    'empty environment with absolutely no people, pedestrians, human silhouettes or human '
    'shadows. Keep the ending view consistent with its final shot.'
)
REACTION_DIALOGUE_RULE = (
    'Preserve exact original dialogue words, ownership and source order. Long source dialogue '
    'may continue across shot cuts and consecutive 10-second segments as non-overlapping '
    'exact-source fragments; never require the whole sentence or paragraph in one shot or '
    'segment. Leave the untouched suffix at the exact original cursor. Favor motivated '
    'speaker-to-listener emotional reaction cuts during long dialogue instead of keeping '
    'one speaker in one shot for the entire speech. While A continues real speech over a '
    'close-up of listener B, retain A as speaker with voice_mode=off_screen (O.S.); B reacts '
    'only with eyes, facial expression or source-required actions, with mouth still and no '
    'speech or lip-sync. Split the exact words at the cut without repeating them. When the '
    'camera returns to A actually speaking, A may use spoken with natural lip-sync. B may '
    'speak only when B\'s own original turn arrives. Never add a listener response, change '
    'speaker, move a later turn earlier, omit words or duplicate speech. '
    'Inner OS, thoughts and inner_monologue map to internal, not spoken or real off_screen '
    'conversation. During internal dialogue, even its owner in close-up keeps the mouth '
    'still with absolutely no talking or lip-sync; convey it only through eyes, expression '
    'and source-required actions. Preserve the original inner words, owner and order; '
    'never give them to another person. Keep explicit narration/recorded V.O. distinct '
    'from both inner voice and real O.S. speech. '
    'Use a normal, natural, balanced conversational pace: neither too fast nor too slow, '
    'with source-appropriate emotion, breathing and pauses. Never accelerate to fit, '
    'delete words, or artificially slow or stretch speech to fill 10 seconds. Fixed word '
    'or character rates are not content rejection limits; consume a shorter exact-source '
    'prefix when natural delivery needs more time. Keep each timed fragment inside its '
    'shot and keep the ending-state timeline fields legal. Do not force a half-second '
    'silent pause, shorten dialogue or stop source-required motion to create a hold.'
)
REACTION_VOICE_RULE = (
    'Voice identity stays with its original speaker across spoken, real O.S. and inner OS '
    'delivery. A runtime audio reference explicitly bound to that person takes precedence '
    'over any generated voice description; never borrow another person\'s reference. '
    'For an unbound speaker, including walk-on characters, use only source- or AI-explicit '
    'identity gender and age: a male character needs a male voice, a female character a '
    'female voice, and adult/child delivery follows the stated age. Do not infer identity '
    'from a name. If gender or age is unknown, keep the unspecified dimension neutral '
    'rather than assigning it. The optional dialogue.voice_identity object may contain '
    'gender=male|female|unknown, age_group=adult|child|unknown, '
    'evidence=source|api|unknown and a concise English descriptor. It describes a fallback '
    'voice and never authorizes or creates an audio reference or an audio-generation task.'
)
REACTION_SOUND_RULE = (
    'SOURCE-REQUIRED SOUND for this new reaction policy replaces older blanket prohibitions '
    'on source-required in-scene singing or playback-device music. No added background music, '
    'score, emotional or suspense music, transition music, whooshes, chimes or other added '
    'transition effects. Preserve in-scene singing and diegetic music from a radio, television, '
    'phone or other playback device only when the original script explicitly requires them. '
    'Keep exact source dialogue and required sung words with their original speaker and order. '
    'Use only environment or action sounds explicitly written in the source or necessary for '
    'its actual scene and actions, including supported birds, footsteps and a closing door; '
    'do not invent a generic ambience track or hypothetical sounds. Ordinary speech uses a '
    'normal, natural, balanced pace, never accelerated or stretched to fill a clip. '
    'non_diegetic_music is always N/A.'
)
REACTION_WARDROBE_RULE = (
    'WARDROBE CONTINUITY GUIDANCE: use the already generated AI assets and their LOOK order, '
    'episode usage and scene assignments as the primary wardrobe plan; do not recalculate '
    'or replace that plan while generating shots. For leads, the suggested three daily LOOKs '
    'use the most frequent original clothing descriptions, with missing choices supplied by '
    'the AI, and cover approximate whole-episode thirds in early, middle and late order. '
    'Reuse an existing banquet LOOK for an actual source banquet and an existing own-wedding '
    'LOOK for that person\'s own wedding, in the source story order. For an important supporting '
    'character without a banquet, the suggested two daily LOOKs cover the first and second '
    'episode halves; with a banquet, use one daily LOOK throughout the whole story plus one '
    'banquet LOOK at that banquet. Attending someone else\'s wedding keeps the supporting '
    'character\'s daily LOOK and does not add a wedding outfit. Other clothing categories use '
    'the existing daily LOOKs; never temporarily create an extra LOOK or asset in a shot. '
    'These counts and episode divisions are generation hints, not local content rejection '
    'rules; the supplied AI-assigned LOOK usage and order take precedence. A bound LOOK '
    'reference alone defines static clothing, footwear and accessories: do not redescribe '
    'their appearance in shot or video prose. Preserve exact source-required clothing actions '
    'and temporary conditions, such as taking off a coat, wetness or blood, on the same LOOK.'
)
REACTION_REQUEST_RULE = ('CALLER-FROZEN SOURCE DIALOGUE AND REACTION POLICY '
                         + REACTION_PROMPT_POLICY + ':\n'
                         + 'This replaces older shot-count, blanket wide-shot prohibitions, '
                         'whole-line-in-one-shot instructions and numerical speaking-rate ceilings.\n'
                         + REACTION_FRAMING_RULE + '\n'
                         + REACTION_DIALOGUE_RULE + '\n' + REACTION_VOICE_RULE
                         + '\n' + REACTION_SOUND_RULE + '\n' + REACTION_WARDROBE_RULE)
H3_STORY_SOUND_RULE = (
    'Use only source-required dialogue and singing performed in the scene, plus physically '
    'motivated synchronized action sounds and on-location ambience, including footsteps, '
    'collisions and birds where supported by the scene. Preserve the source words and '
    'story-required sounds. No background music, score, emotional or suspense music, '
    'transition music, transition whooshes, chimes or added transition sound effects. '
    'Scene-performed singing required by the source remains audible; do not treat it as '
    'background score. Deliver dialogue at a normal natural conversational pace, neither '
    'rushed nor artificially slow, with breathing, plausible pauses and appropriate emotion. '
    'Never speed up or stretch speech to fill a fixed clip. Dialogue planning must allow '
    'natural speaking time across consecutive source-ordered segments without deleting, '
    'rewriting or duplicating dialogue.'
)
H3_REFERENCE_WARDROBE_RULE = (
    'When a selected LOOK has an approved dressed-person reference image, let that image '
    'define outfit appearance. Do not repeat its clothing style, color or material in '
    'Chinese shot descriptions, English video directions, summaries or continuity prose. '
    'Keep the selected reference ID, acting, dialogue, camera framing and source-required '
    'clothing actions or changing conditions, such as removing a coat, getting wet or '
    'bloodstains. For an inline person without a clothing reference image, describe the '
    'source-grounded appearance needed for this shot; do not invent an image binding.'
)
# The original rule is part of stored compile identities. Opt into this stronger
# contract with a caller-frozen marker instead of changing old video requests.
H3_LOOK_REFERENCE_ONLY_VERSION = 1
H3_LOOK_REFERENCE_ONLY_TOKEN = 'H3_LOOK_REFERENCE_ONLY_V1'
H3_LOOK_REFERENCE_ONLY_RULE = (
    'For any storyboard character assigned a supplied LOOK reference, that reference '
    'alone defines clothing, footwear and accessory appearance. Image generation '
    'and approval belong to later image/video steps; a pending reference image '
    'does not permit static clothing prose. Do not repeat or add '
    'garment types, colors, styles, materials, cuts, patterns, footwear or accessories '
    'for that character in Chinese shot descriptions, English video directions, '
    'summaries, continuity, end-state prose or any other prompt field. Keep the '
    'selected LOOK ID and necessary concise state tags for continuity. For an '
    'unbound or inline person without a clothing reference image, source-grounded '
    'clothing details may be described when needed; do not invent unsupported '
    'costume facts or image bindings. Preserve source-required clothing actions '
    'or state changes, such as removing an outer layer, getting wet, bloodstains '
    'or damage, in the shot where they occur; these do not create a different LOOK.'
)
H3_SCREEN_TEXT_RULE = (
    'No subtitles, captions, dialogue text overlays, logos, watermarks or added on-screen '
    'text. Only script-required in-world prop writing or signs may appear, in their actual '
    'physical scene location; never turn spoken dialogue into displayed text.'
)
SHOT_SCALE_LABELS = {
    'medium': 'Medium shot',
    'medium_close': 'Medium close shot',
    'close': 'Close shot',
    'close_up': 'Close-up',
}
CURRENT_SHOT_SCALE_LABELS = {**SHOT_SCALE_LABELS,'wide':'Wide shot','long':'Long shot'}


def reaction_prompt_enabled(context: dict[str, Any]) -> bool:
    """Only explicitly frozen new inputs/segments use the changed directions."""
    if REACTION_PROMPT_FIELD in context:
        value = context[REACTION_PROMPT_FIELD]
    else:
        state = context.get('end_state')
        if not isinstance(state, dict) or REACTION_PROMPT_STATE not in state:
            return False
        value = state[REACTION_PROMPT_STATE]
    if value != REACTION_PROMPT_POLICY:
        raise ValueError('Unsupported source dialogue reaction prompt policy')
    return True


def _reaction_voice_direction(utterance: dict[str, Any], identity: str) -> str:
    """Render typed AI/source evidence, never infer gender from prose or a name."""
    info = utterance.get('voice_identity')
    if not isinstance(info, dict):
        info = {}
    known = info.get('evidence') in ('source', 'api')
    gender = info.get('gender') if known else 'unknown'
    age = info.get('age_group') if known else 'unknown'
    terms = []
    if age in ('adult', 'child'):
        terms.append(age)
    if gender in ('male', 'female'):
        terms.append(gender)
    fallback = ('a natural ' + ' '.join(terms) + ' voice' if terms else
                'a natural voice with unspecified gender and age kept neutral')
    unspecified = []
    if gender not in ('male', 'female') and terms:
        unspecified.append('do not assign an unknown gender')
    if age not in ('adult', 'child') and terms:
        unspecified.append('do not assign an unknown age')
    suffix = '; ' + '; '.join(unspecified) if unspecified else ''
    return (f'Voice identity for {identity}: use its explicitly matched runtime audio reference '
            f'when supplied; otherwise use {fallback}{suffix}. Keep this same personal voice '
            'for real off-screen speech and inner voice; never transfer another person\'s audio.')


def h3_prompt_policy_version(segment: dict[str, Any]) -> int | None:
    """Use only a caller-applied policy marker; legacy segments retain exact prompts."""
    state = segment.get('end_state')
    if not isinstance(state, dict) or '_h3_prompt_policy_version' not in state:
        return None
    version = state['_h3_prompt_policy_version']
    if type(version) is not int or version != H3_PROMPT_POLICY_VERSION:
        raise ValueError('Unsupported H3 prompt policy version')
    return version


def look_reference_only_version(segment: dict[str, Any]) -> int | None:
    """Read the caller-frozen contract; never infer it from clothing prose."""
    state = segment.get('end_state')
    if not isinstance(state, dict) or '_look_reference_only_version' not in state:
        return None
    version = state['_look_reference_only_version']
    if type(version) is not int or version != H3_LOOK_REFERENCE_ONLY_VERSION:
        raise ValueError('Unsupported LOOK-reference-only prompt version')
    return version


def is_structured_segment(segment: dict[str, Any]) -> bool:
    state = segment.get('end_state')
    shots = segment.get('shots')
    return (segment.get('schema_version') == 2
            or isinstance(state, dict) and state.get('_schema_version') == 2
            or isinstance(shots, list) and bool(shots)
            and isinstance(shots[0], dict) and 'video_direction' in shots[0])


def _timestamp(seconds: float) -> str:
    minutes, remainder = divmod(float(seconds), 60)
    return f'{int(minutes):02d}:{remainder:06.3f}'


def dialogue_language(segment: dict[str, Any]) -> str:
    """Return the spoken language, including the marker kept in stored end state."""
    state = segment.get('end_state')
    stored = state.get('_dialogue_language') if isinstance(state, dict) else None
    language = segment.get('dialogue_language', stored)
    if language is None:
        return 'English'
    if not isinstance(language, str) or language not in {'English', 'Chinese'}:
        raise ValueError('dialogue_language must be English or Chinese')
    return language


