"""Compact only known renderer-generated directions; preserve authored story and speech."""
import re
from .directing_rules import SPEECH_PACE, SPATIAL_EXECUTION
from .video_constraints import SPEECH_OWNERSHIP, MOUTH_AUTHORITY

_COMPACT = {
    SPEECH_PACE: 'Speak naturally with source-supported emotion and pace. Keep every word clear and complete; do not rush, repeat or omit. Maintain the same speaker and voice across cuts.',
    SPEECH_OWNERSHIP: (MOUTH_AUTHORITY + ' Preserve each locked speaker, addressee, timing and exact words. One voice at a time. Use the speaker’s own audio reference or their documented voice; never borrow another person’s voice. A cut never transfers or restarts speech.'),
    SPATIAL_EXECUTION: 'Keep the locked screen positions, eyelines and movement direction on the established side of the 180-degree axis. Change side only through the planned movement or re-establishing view. Cuts do not reset location or time; honor an explicitly planned scene or time change.',
}


_DIALOGUE_BLOCK = re.compile(r'(<\s*d(?=[\s/>])[^>]*>.*?<\s*/\s*d\s*>)', re.I | re.S)
_LEGACY_VOICE_PROSE = {
    'is the accent, voice timbre and delivery reference for ': 'is the accent and voice timbre reference for ',
    'is the voice timbre and delivery reference for ': 'is the voice timbre reference for ',
    'using the accent, voice timbre and delivery referenced from <Audio ': 'using the accent and voice timbre referenced from <Audio ',
    'using the voice timbre and delivery referenced from <Audio ': 'using the voice timbre referenced from <Audio ',
    ' Speak only the dialogue specified for each shot. Do not reproduce the recording’s words or background sound.': '',
    'reference - use voice quality only, without copying the recorded words.': 'reference - use voice timbre from this recording.',
}


def refresh_reference_voice_prose(prompt):
    """Refresh renderer wording outside the frozen source dialogue only."""
    parts = _DIALOGUE_BLOCK.split(prompt)
    for index in range(0, len(parts), 2):
        for previous, current in _LEGACY_VOICE_PROSE.items():
            parts[index] = parts[index].replace(previous, current)
    return ''.join(parts)


def compact_prompt(prompt):
    """Exact known generated paragraphs only; no fuzzy deletion of user text."""
    parts = _DIALOGUE_BLOCK.split(refresh_reference_voice_prose(prompt))
    for i in range(0, len(parts), 2):
        for original, replacement in _COMPACT.items():
            parts[i] = parts[i].replace(original, replacement)
    prompt = ''.join(parts)
    # In this specific generated pair, the first sentence already instructs
    # that the only visible internal-voice character stays closed-mouth.
    rows = prompt.splitlines()
    out = []
    for row in rows:
        match = re.fullmatch(r'During this line, (<Subject \d+>) react with lips closed by default; allow only a specific source-required nonverbal mouth action, never lip-sync the speaker\.', row)
        previous = out[-1] if out else ''
        if match and previous.startswith('At ') and match.group(1) in previous and 'The visible character keeps lips closed by default;' in previous:
            continue
        out.append(row)
    return '\n'.join(out)


def compact_generated_retention(fields):
    """Drop only the renderer's automatic reference recap, never authored content."""
    value = fields.get('retention_analysis') or ''
    rows = [row for row in value.splitlines() if row.strip()]
    if rows and all(re.fullmatch(r'<Subject \d+> \(appears in (?:\[Shot \d+\](?:, )?)+\): fully_preserved - retain its referenced identity or spatial layout; use the locked lighting and action\.', row)
                    or re.fullmatch(r'<Audio \d+>: reference - use voice quality only, without copying the recorded words\.', row) for row in rows):
        fields['retention_analysis'] = 'N/A'
    if fields.get('summary') == '[reference generation] Follow the locked directing plan.':
        fields['summary'] = 'N/A'
