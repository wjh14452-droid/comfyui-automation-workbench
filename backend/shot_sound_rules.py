"""Source-owned sound, scoped to a single shot unless physically continuous."""
import re

AMBIENCE_SCHEMA = ("One short English description of quiet natural location ambience common to every shot, "
                   "or N/A. Exclude transient events, speech, cue lists and emotional underscore.")
DIRECTOR = (
    "Plan raw synchronous location audio. Put each audible action only in the shot where its cause occurs, "
    "once, at contact. A cut, a camera move or a screen appearing produces no sound by itself. "
    "A delivery note stays on its locked line. With no dialogue, retain only physical actions and natural ambience."
)
EXPANSION = (
    "Use raw synchronized production sound. overall_soundscape is only the continuous natural background "
    "shared by all shots or N/A. Inside an existing shot string, after the visible performance, end with "
    "'Location sound: ' followed by only the short, source-supported physical sounds of that shot, in order. "
    "If none, use 'Location sound: ambience only.' The caller adds assigned dialogue, including voice-over, separately. "
    "Each sound occurs at its cause. An action spanning a cut does not repeat its sound. "
    "No cue for a camera move, a cut, a mood or a visible reaction alone. Keep all sound out of the summary."
)
EXECUTION = ("Raw synchronized location recording. Only the assigned voices, natural ambience and listed action "
             "sounds at their source. Cuts stay quiet.")
NONVERBAL = EXECUTION.replace('the assigned voices, ', '')

def recording_rule(wire):
    return EXECUTION if any(x.get('text') and x.get('delivery') != 'visual_only'
                            for x in wire.get('dialogue') or ()) else NONVERBAL

PREVIOUS_EXECUTION = ("Play only the specified sounds, once at their stated action. Keep quiet pauses silent. "
                      "Across cuts, carry only sound that is still continuing.")
# The expansion uses an optional suffix within an existing shot. Never scan
# literal screen text, quoted speech or audio tags for a sound assignment.
_SUFFIX = re.compile(r"(?is)^(.+?[.!?])\s+Location sound:\s*([^<>{}\r\n]+?)\s*$")

def split_execution(text):
    match = _SUFFIX.fullmatch(text)
    if not match or 'Location sound:' in match[1]:
        return text, ''
    from .uniform_visual_rules import mask_locked_text
    if not re.search(r'(?i)Location sound:', mask_locked_text(text)[match.end(1):match.start(2)]):
        return text, ''
    return match[1], match[2].strip()

def sound_row(cue, has_voice):
    # Old directions can already name a physical sound in their action.
    # Preserve it there instead of extracting or replaying it globally.
    if not cue:
        sources = 'natural ambience and the physical sounds of the stated actions only.'
    elif cue.strip().lower().strip(' .') in ('ambient only','ambience only','ambient sound only','n/a','none'):
        sources = 'natural ambience only.'
    else:
        sources = 'natural ambience with ' + cue.rstrip(' .') + '.'
    return 'Location sound: ' + ('assigned voice track plus ' if has_voice else '') + sources


# A global bed is common to every shot. Do not loop a local voice/action
# across cuts. Source actions and their translated execution stay in place.
_BEDS = (
    (re.compile(r'\b(?:chatter|conversations?|murmurs?|whispers?|babble)\b', re.I),
     re.compile(r'议论|低语|交谈|低声谈|私语|喧哗|嘈杂|嘀咕|\b(?:talk(?:ing)?|chatter|convers\w*|murmur\w*|whisper\w*)\b', re.I),
     'indistinct room murmur without intelligible words'),
    (re.compile(r'\b(?:sob(?:s|bing)?|crying|weeping)\b', re.I),
     re.compile(r'泣|哭|哽咽|\b(?:sobs?|sobbing|crying|cries|weeping|weeps?)\b', re.I),
     'the scripted wordless crying'),
)
_SCORE = re.compile(r'\b(?:music|musical score|soundtrack|underscore|background score|orchestral swell)\b', re.I)

def location_mix(wire):
    """Return (original shared sound, replacement or None, cues keyed by shot).
    Only use action evidence, never dialogue mentions or guesses about an actor.
    """
    segment = wire.get('segment') or {}
    bed = (segment.get('video_prompt_fields') or {}).get('overall_soundscape') or ''
    if not isinstance(bed, str) or not bed or any(c in bed for c in ('<d>', '"', '“', '\n')):
        return '', None, {}
    actions = wire.get('source_actions') or {}
    selected = [item for item in _BEDS if item[0].search(bed)] if actions else []
    if not selected and not _SCORE.search(bed):
        return bed, None, {}
    cues = {}
    for n, shot in enumerate(segment.get('shots') or (), 1):
        raw = ' '.join(a for a in actions.get(str(n), ()) if isinstance(a,str))
        execution = shot.get('video_direction') or ''
        for _, evidence, cue in selected:
            # Already in the action: never ask for a second performance.
            if evidence.search(raw) and not evidence.search(execution):
                cues.setdefault(n, []).append(cue)
    # Retain independent physical details such as glass and chip sounds.
    parts = re.split(r',\s+(?:with\s+)?|\s+with\s+|\s+and\s+', bed, flags=re.I)
    kept = [x.strip(' .') for x in parts if re.search(r'\b(?:ambience|room tone|wind|rain|clicks?|clinks?|waves?)\b', x, re.I)
            and not _SCORE.search(x) and not any(test.search(x) for test,_,_ in selected)]
    clean = ' and '.join(kept).strip()
    return bed, (clean[:1].upper()+clean[1:]+'.' if clean else 'Natural location ambience.'), cues

def overlaps_voice(shot, dialogue):
    start, end = shot.get('start'), shot.get('end')
    return any(line.get('text') and line.get('delivery') != 'visual_only'
        and all(isinstance(v, (float, int)) for v in (start, end, line.get('start'), line.get('end')))
        and line['start'] < end and line['end'] > start for line in dialogue)

def scoped_cue(cue, extra):
    # This slot is for physical sources, never background scoring.
    if _SCORE.search(cue) or (extra and cue.strip(' .').lower() in ('ambient only','ambience only','ambient sound only','n/a','none')):
        cue = ''
    return ' and '.join(x for x in (cue.rstrip(' .'), *extra) if x)
